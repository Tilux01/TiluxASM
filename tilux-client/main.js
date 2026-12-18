const { app, BrowserWindow, ipcMain, Notification, nativeImage, Menu, shell, nativeTheme, Tray } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const { spawn, exec } = require('child_process');
const { sendOtpEmail, verifyOtpLocally } = require('./mailer');

// ── Process identity ────────────────────────────────────────────────────────
// The OS process list (ps, top, Task Manager, xprop WM_CLASS) must report
// "TiluxASM" instead of the generic "electron" runtime name.
app.setName('TiluxASM');
try { process.title = 'TiluxASM'; } catch (_) {}
try { app.commandLine.appendSwitch('class', 'TiluxASM'); } catch (_) {}

// ── Legacy user-data adoption ───────────────────────────────────────────────
// app.setName() above moves Electron's default userData folder to
// "TiluxASM", but existing installs already keep their backend, venv,
// settings.json, pairing tokens and chat history inside "Tilux" (packaged) or
// "tilux-client" (dev). Adopt the legacy folder when it is the only one that
// has a backend, otherwise the app would look like a brand new install and
// lose the user's account, pairing and voice settings.
try {
    const appDataDir = app.getPath('appData');
    const newUserData = path.join(appDataDir, 'TiluxASM');
    const legacyUserData = ['Tilux', 'tilux-client']
        .map((n) => path.join(appDataDir, n))
        .find((d) => fs.existsSync(path.join(d, 'backend')));
    if (legacyUserData && !fs.existsSync(path.join(newUserData, 'backend'))) {
        app.setPath('userData', legacyUserData);
        try { process.env.TILUX_USER_DATA = legacyUserData; } catch (_) {}
    }
} catch (_) {}

// Lightweight & Performance Flags
// Limits V8 heap to prevent runaway memory usage, disables expensive native occlusion checks on Windows
app.commandLine.appendSwitch('js-flags', '--expose-gc --max-old-space-size=256');
app.commandLine.appendSwitch('disable-features', 'CalculateNativeWinOcclusion');

// Enforce dark mode for native window chrome (enables dark titlebar on macOS automatically without manual styling)
nativeTheme.themeSource = 'dark';

// Enforce single-instance lock: prevents multiple instances from colliding over Chromium cache, quota DB, and backend ports
const gotTheLock = app.requestSingleInstanceLock();
if (!gotTheLock) {
    app.quit();
    process.exit(0);
}

// Completely disable Electron default application menu across all windows
Menu.setApplicationMenu(null);

let pyProc = null;
let mainWindow = null;
let tray = null;
let isAppQuitting = false;
// The Python backend is a long-lived background service: closing the Electron
// shell must never take it down unless the user explicitly asks for it.
let keepBackendOnQuit = true;
let shutdownStarted = false;

app.on('second-instance', (event, commandLine, workingDirectory) => {
    if (Array.isArray(commandLine) && commandLine.includes('--widget')) {
        createWakeWindow(true);
        return;
    }
    if (mainWindow) {
        if (mainWindow.isMinimized()) mainWindow.restore();
        mainWindow.show();
        mainWindow.focus();
    }
});

function copyDirectory(src, dest) {
    if (!fs.existsSync(dest)) {
        fs.mkdirSync(dest, { recursive: true });
    }
    const entries = fs.readdirSync(src, { withFileTypes: true });
    for (let entry of entries) {
        const srcPath = path.join(src, entry.name);
        const destPath = path.join(dest, entry.name);
        if (entry.isDirectory()) {
            copyDirectory(srcPath, destPath);
        } else {
            fs.copyFileSync(srcPath, destPath);
        }
    }
}

function syncBackendCode(src, dest) {
    if (!fs.existsSync(src)) return;
    if (!fs.existsSync(dest)) {
        fs.mkdirSync(dest, { recursive: true });
    }
    const PRESERVED_ITEMS = new Set([
        'settings.json', 'user_personal.json', 'memory.json', 'chat_sessions.json',
        'host_id.txt', 'pair_token.txt', 'backend_startup.log', 'cloud_bridge.log',
        '.setup_complete', 'venv', 'uploads', 'vosk-model'
    ]);
    
    try {
        const entries = fs.readdirSync(src, { withFileTypes: true });
        for (let entry of entries) {
            if (entry.name === '__pycache__' || entry.name.endsWith('.pyc')) {
                continue;
            }
            const srcPath = path.join(src, entry.name);
            const destPath = path.join(dest, entry.name);

            if (PRESERVED_ITEMS.has(entry.name)) {
                // If it doesn't exist yet, seed it with the default template
                if (!fs.existsSync(destPath)) {
                    if (entry.isDirectory()) {
                        copyDirectory(srcPath, destPath);
                    } else {
                        try { fs.copyFileSync(srcPath, destPath); } catch (_) {}
                    }
                }
                continue;
            }

            if (entry.isDirectory()) {
                // Standalone Python runtime executes directly from resourcesBackend/runtime; never copy or follow symlinks into userData
                if (entry.name === 'runtime') {
                    continue;
                }
                syncBackendCode(srcPath, destPath);
            } else {
                // Always overwrite code files (.py, .pyd, .so, etc.) so updates immediately take effect!
                try {
                    fs.copyFileSync(srcPath, destPath);
                    // Clear any stale cached pyc if present
                    const pycName = `${path.parse(entry.name).name}.cpython-*.pyc`;
                    const pycacheDir = path.join(dest, '__pycache__');
                    if (fs.existsSync(pycacheDir)) {
                        try {
                            const cached = fs.readdirSync(pycacheDir);
                            for (const c of cached) {
                                if (c.startsWith(path.parse(entry.name).name)) {
                                    fs.unlinkSync(path.join(pycacheDir, c));
                                }
                            }
                        } catch (_) {}
                    }
                } catch (err) {
                    if (err.code === 'EBUSY') {
                        // File is currently locked by active backend process; perfectly normal when reusing running process
                        console.log(`[Sync] ${entry.name} currently in-use by running backend, skipped.`);
                    } else {
                        console.error(`[Sync] Failed to sync ${entry.name}:`, err);
                    }
                }
            }
        }
    } catch (e) {
        console.error('[Sync] Error during syncBackendCode:', e);
    }
}

function findSystemPython() {
    if (process.platform !== 'win32') {
        return 'python3';
    }
    const candidates = [
        path.join(process.env.LOCALAPPDATA || '', 'Programs', 'Python', 'Python312', 'python.exe'),
        path.join(process.env.LOCALAPPDATA || '', 'Programs', 'Python', 'Python311', 'python.exe'),
        path.join(process.env.ProgramFiles || 'C:\\Program Files', 'Python312', 'python.exe'),
        path.join(process.env.ProgramFiles || 'C:\\Program Files', 'Python311', 'python.exe'),
        'C:\\Python312\\python.exe',
        'C:\\Python311\\python.exe'
    ];
    for (const cand of candidates) {
        if (fs.existsSync(cand)) {
            return `"${cand}"`;
        }
    }
    return 'python';
}

let bootFailure = null;

function detectGlibcVersion() {
    if (process.platform !== 'linux') return null;
    try {
        const out = require('child_process').execSync('ldd --version', { encoding: 'utf-8', timeout: 4000, stdio: ['ignore', 'pipe', 'ignore'] });
        const m = out.match(/(\d+\.\d+)\s*$/m) || out.match(/(\d+\.\d+)/);
        return m ? m[1] : null;
    } catch (_) {
        return null;
    }
}

function readLogTail(filePath, maxLines) {
    try {
        if (!fs.existsSync(filePath)) return '';
        const buf = fs.readFileSync(filePath);
        const slice = buf.slice(Math.max(0, buf.length - 80000)).toString('utf-8');
        return slice.split(/\r?\n/).slice(-maxLines).join('\n').trim();
    } catch (_) {
        return '';
    }
}

function buildBootDiagnosis(backendCwd, pyExe, script) {
    const logPath = backendCwd ? path.join(backendCwd, 'backend_startup.log') : '';
    const logTail = logPath ? readLogTail(logPath, 60) : '';
    const glibc = detectGlibcVersion();
    const hints = [];

    if (/version `?GLIBC_|GLIBC_[0-9.]+.*not found/i.test(logTail)) {
        hints.push(`The compiled engine modules need a newer system C library (glibc) than this Linux install provides${glibc ? ` (detected glibc ${glibc})` : ''}. Ubuntu 22.04 or newer, Linux Mint 21 or newer, or Debian 12 or newer are required.`);
    }
    const modMatch = logTail.match(/(?:ModuleNotFoundError|ImportError):\s*([^\r\n]+)/i);
    if (modMatch) {
        hints.push(`The local Python engine could not load a required module (${modMatch[1].trim()}). Reinstall or update Tilux so all engine files and dependencies are unpacked.`);
    }
    if (/No such file or directory/i.test(logTail) && /python/i.test(logTail)) {
        hints.push('The bundled Python interpreter could not be started. Reinstall the app, or install python3 and run it from a terminal to see the error.');
    }
    if (/EACCES|Permission denied/i.test(logTail)) {
        hints.push('The app is not allowed to read or execute its own files. Check the permissions of the installation folder and of the app data folder.');
    }
    if (/Address already in use|EADDRINUSE/i.test(logTail)) {
        hints.push('Another program is already listening on port 8932. Close it, or quit any other running copy of Tilux, then retry.');
    }
    if (!logTail) {
        hints.push('The backend never wrote anything to its startup log, which means it could not be launched at all.');
    }
    if (!hints.length) {
        hints.push('The backend stopped before it could answer on its local port. The last lines of its log are shown below.');
    }

    const lines = [
        'Tilux ASM backend startup failure report',
        `when: ${new Date().toISOString()}`,
        `app version: ${app.getVersion()}`,
        `platform: ${process.platform} ${os.release()} (${process.arch})`,
        `glibc: ${glibc || 'n/a'}`,
        `electron: ${process.versions.electron}`,
        `interpreter: ${pyExe || 'unknown'}`,
        `server script: ${script || 'unknown'}`,
        `working dir: ${backendCwd || 'unknown'}`,
        '',
        'Findings:',
        ...hints.map(h => `- ${h}`),
        '',
        'Last 60 log lines:',
        logTail || '(empty)'
    ];
    const report = lines.join('\n');
    let reportPath = '';
    try {
        reportPath = path.join(backendCwd || app.getPath('userData'), 'startup_diagnosis.txt');
        fs.writeFileSync(reportPath, report, 'utf-8');
    } catch (_) {}
    return { hints, logTail, glibc, reportPath, platform: process.platform, interpreter: pyExe || '' };
}

function resolveBundledPython(resourcesBackend) {
    if (!resourcesBackend) return null;
    const candidates = process.platform === 'win32'
        ? [path.join(resourcesBackend, 'runtime', 'python.exe')]
        : [
            path.join(resourcesBackend, 'runtime', 'bin', 'python3'),
            path.join(resourcesBackend, 'runtime', 'bin', 'python3.11')
        ];
    for (const cand of candidates) {
        if (fs.existsSync(cand)) {
            if (process.platform !== 'win32') {
                try { fs.chmodSync(cand, 0o755); } catch (_) {}
            }
            return cand;
        }
    }
    return null;
}

function buildBackendEnv(backendCwd, resourcesBackend) {
    const customEnv = Object.assign({}, process.env, {
        TILUX_USER_DATA_DIR: backendCwd,
        TILUX_RESOURCES_DIR: resourcesBackend,
        TILUX_APP_VERSION: app.getVersion(),
        PYTHONPATH: app.isPackaged
            ? [backendCwd, resourcesBackend, path.join(resourcesBackend, 'executors')].filter(Boolean).join(path.delimiter)
            : (process.env.PYTHONPATH || '')
    });
    if (app.isPackaged) {
        delete customEnv.PYTHONHOME;
        if (process.platform === 'linux') {
            const bundledLibDir = path.join(resourcesBackend, 'runtime', 'lib');
            customEnv.LD_LIBRARY_PATH = process.env.LD_LIBRARY_PATH
                ? `${bundledLibDir}${path.delimiter}${process.env.LD_LIBRARY_PATH}`
                : bundledLibDir;
        }
    }
    return customEnv;
}

async function setupAndRunBackend() {
    let script, pyExe, backendCwd;

    if (app.isPackaged) {
        const userDataPath = app.getPath('userData');
        backendCwd = path.join(userDataPath, 'backend');
        const resourcesBackend = path.join(process.resourcesPath, 'backend');
        
        // Ensure userData/backend directory exists for writable files (e.g. host_id, settings)
        if (!fs.existsSync(backendCwd)) {
            fs.mkdirSync(backendCwd, { recursive: true });
        }

        // ALWAYS sync the latest backend code files from app package to userData/backend on launch
        // This ensures updates never run old stale code files (e.g. voice.py, server.py, brain.py)
        if (fs.existsSync(resourcesBackend)) {
            console.log('[Tilux] Syncing latest backend code from package to userData/backend...');
            syncBackendCode(resourcesBackend, backendCwd);
        }

        // Check for cross-platform pre-bundled standalone runtime
        const bundledPython = resolveBundledPython(resourcesBackend);

        if (bundledPython) {
            console.log(`[Tilux] Pre-bundled standalone Python runtime found: ${bundledPython}`);
            pyExe = bundledPython;
            script = fs.existsSync(path.join(backendCwd, 'server.py')) 
                ? path.join(backendCwd, 'server.py') 
                : path.join(resourcesBackend, 'server.py');
            
            // Ensure userData/backend directory exists for writable files (e.g. host_id, settings)
            if (!fs.existsSync(backendCwd)) {
                fs.mkdirSync(backendCwd, { recursive: true });
            }
            
            // Copy default configs if not already in userData
            for (const conf of ['settings.json', 'user_personal.json', 'wake_greetings.json']) {
                const srcConf = path.join(resourcesBackend, conf);
                const destConf = path.join(backendCwd, conf);
                if (fs.existsSync(srcConf) && !fs.existsSync(destConf)) {
                    try { fs.copyFileSync(srcConf, destConf); } catch (_) {}
                }
            }
            // Ensure .setup_complete flag is written so setup wizard never prompts
            try {
                fs.writeFileSync(path.join(backendCwd, '.setup_complete'), 'bundled_complete');
            } catch (_) {}
        } else {
            // Legacy / unbundled fallback
            const venvPath = path.join(backendCwd, 'venv');
            pyExe = process.platform === 'win32' ? 
                path.join(venvPath, 'Scripts', 'python.exe') : 
                path.join(venvPath, 'bin', 'python3');
                
            script = path.join(backendCwd, 'server.py');
            const setupCompleteFile = path.join(backendCwd, '.setup_complete');
            
            if (!fs.existsSync(setupCompleteFile) || !fs.existsSync(pyExe)) {
                console.log('First launch or broken install detected. Setting up backend...');
                
                if (fs.existsSync(venvPath)) {
                    fs.rmSync(venvPath, { recursive: true, force: true });
                }
                
                if (mainWindow) mainWindow.loadFile(path.join(__dirname, 'src', 'loading.html'));
                await new Promise(r => setTimeout(r, 1000));
                
                if (mainWindow) mainWindow.webContents.send('installation-status', 'Copying AI files to user data...');
                if (fs.existsSync(resourcesBackend)) {
                    copyDirectory(resourcesBackend, backendCwd);
                }
                
                try {
                    const pythonCmd = findSystemPython();
                    if (mainWindow) mainWindow.webContents.send('installation-status', 'Creating virtual environment (this may take a minute)...');
                    
                    function runSpawn(cmd, args, cwdStr) {
                        return new Promise((res, rej) => {
                            const child = spawn(cmd, args, { cwd: cwdStr, shell: true, windowsHide: true });
                            child.stdout.on('data', data => {
                                const lines = data.toString().split('\n').map(l => l.trim()).filter(l => l);
                                if (mainWindow && lines.length > 0) {
                                    mainWindow.webContents.send('installation-status', lines[lines.length - 1]);
                                }
                            });
                            child.stderr.on('data', data => {
                                const lines = data.toString().split('\n').map(l => l.trim()).filter(l => l);
                                if (mainWindow && lines.length > 0) {
                                    mainWindow.webContents.send('installation-status', lines[lines.length - 1]);
                                }
                            });
                            child.on('close', code => {
                                if (code === 0) res();
                                else rej(new Error(`${cmd} exited with code ${code}`));
                            });
                            child.on('error', err => rej(err));
                        });
                    }
                    
                    await runSpawn(pythonCmd, ['-m', 'venv', 'venv'], backendCwd);
                    const pyCmd = process.platform === 'win32' ? path.join('venv', 'Scripts', 'python.exe') : path.join('.', 'venv', 'bin', 'python3');
                    if (mainWindow) mainWindow.webContents.send('installation-status', 'Running system setup (Dependencies & Engines)...');
                    await runSpawn(pyCmd, ['install.py'], backendCwd);
                    fs.writeFileSync(setupCompleteFile, 'done');
                    console.log('Setup complete.');
                    if (mainWindow) mainWindow.webContents.send('installation-status', 'Setup complete! Booting AI...');
                } catch (err) {
                    console.error('Setup error:', err);
                    if (mainWindow) mainWindow.webContents.send('installation-status', 'Setup Notice: ' + err.message + ' (Continuing to launch...)');
                }
                await new Promise(r => setTimeout(r, 1200));
            }
        }
    } else {
        // Dev mode
        backendCwd = path.join(__dirname, '..');
        script = path.join(backendCwd, 'server.py');
        pyExe = process.platform === 'win32' ? 
            path.join(backendCwd, 'venv', 'Scripts', 'python.exe') : 
            path.join(backendCwd, 'venv', 'bin', 'python3');
            
        if (!fs.existsSync(pyExe)) {
            pyExe = process.platform === 'win32' ? 'python' : 'python3';
        }
    }
    
    const http = require('http');
    const checkBackendRunning = () => {
        return new Promise((resolve) => {
            const req = http.get('http://127.0.0.1:8932/api/host_info', (res) => {
                resolve(res.statusCode === 200);
            });
            req.on('error', () => resolve(false));
            req.setTimeout(800, () => {
                req.destroy();
                resolve(false);
            });
        });
    };

    let childExited = false;
    const isRunning = await checkBackendRunning();
    if (!isRunning) {
        const spawnArgs = script ? [script] : [];
        const resourcesBackend = path.join(process.resourcesPath || '', 'backend');
        const customEnv = buildBackendEnv(backendCwd, resourcesBackend);
        // Write persistent startup logs to userData/backend/backend_startup.log (rotate above 1.5MB)
        const logFilePath = path.join(backendCwd, 'backend_startup.log');
        const oldLogPath = path.join(backendCwd, 'backend_startup.log.old');
        let logStream = null;
        try {
            if (fs.existsSync(logFilePath)) {
                const stat = fs.statSync(logFilePath);
                if (stat.size > 1.5 * 1024 * 1024) {
                    try { fs.renameSync(logFilePath, oldLogPath); } catch (_) {}
                }
            }
            logStream = fs.createWriteStream(logFilePath, { flags: 'a' });
            logStream.write(`\n=== Launch ${new Date().toISOString()} ===\n`);
            logStream.write(`pyExe: ${pyExe}\n`);
            logStream.write(`spawnArgs: ${JSON.stringify(spawnArgs)}\n`);
            logStream.write(`cwd: ${backendCwd}\n`);
        } catch (_) {}

        try {
            // NEVER use shell: true on Windows when executing a binary executable!
            // When shell: true is used, cmd.exe /c fails on paths with spaces (e.g. C:\Program Files)
            // The backend is spawned DETACHED with its stdio wired straight to the
            // persistent log file. That way it keeps running - and keeps logging -
            // after the Electron shell exits, with no broken-pipe crashes.
            let childLogFd = 'ignore';
            try { childLogFd = fs.openSync(logFilePath, 'a'); } catch (_) { childLogFd = 'ignore'; }

            pyProc = spawn(pyExe, spawnArgs, {
                cwd: backendCwd,
                shell: false,
                windowsHide: true,
                env: customEnv,
                detached: true,
                stdio: ['ignore', childLogFd, childLogFd]
            });

            // The child holds its own duplicate of the descriptor now - release ours.
            if (typeof childLogFd === 'number') {
                try { fs.closeSync(childLogFd); } catch (_) {}
            }
            try { pyProc.unref(); } catch (_) {}

            console.log('Python backend spawned successfully (detached, survives shell exit).');
            if (logStream) logStream.write(`Spawned PID: ${pyProc.pid} (detached)\n`);
            pyProc.on('error', (err) => {
                childExited = true;
                console.error('Failed to spawn Python process:', err);
                if (logStream) logStream.write(`[ERROR] ${err.stack || err.message}\n`);
            });
            pyProc.on('close', (code) => {
                childExited = true;
                console.log(`Python process closed with code ${code}`);
                if (logStream) logStream.write(`[CLOSE] Process exited with code ${code}\n`);
            });
        } catch (e) {
            childExited = true;
            console.error('Process spawn exception:', e);
            if (logStream) logStream.write(`[EXCEPTION] ${e.stack || e.message}\n`);
        }
    } else {
        console.log('Python backend is already running on port 8932. Reusing active process.');
    }

    // Wait until backend is healthy and responding on port 8932 (up to 25 seconds), failing fast if child crashed
    const startTime = Date.now();
    let backendReady = false;
    while (Date.now() - startTime < 25000) {
        if (await checkBackendRunning()) {
            backendReady = true;
            break;
        }
        if (childExited) {
            await new Promise(r => setTimeout(r, 200));
            if (await checkBackendRunning()) {
                backendReady = true;
            }
            break;
        }
        await new Promise(r => setTimeout(r, 600));
    }
    
    if (!backendReady) {
        console.warn('Backend did not respond on port 8932 within timeout. Loading UI...');
        bootFailure = buildBootDiagnosis(backendCwd, pyExe, script);
        console.warn('Backend boot diagnosis:', bootFailure.hints.join(' | '));
        console.warn('Diagnosis report:', bootFailure.reportPath);
        if (mainWindow && !mainWindow.isDestroyed()) {
            mainWindow.webContents.send('backend-boot-failure', bootFailure);
        }
    } else {
        bootFailure = null;
    }

    if (mainWindow) {
        mainWindow.webContents.session.clearCache().then(() => {
            mainWindow.loadFile(path.join(__dirname, 'src', 'index.html'));
        });
    }
}

// ── Shutdown orchestration ──────────────────────────────────────────────────
// Closing the desktop shell must:
//   1. cancel whatever task the backend is busy with right now,
//   2. leave the Python server (and its tunnel) running in the background,
//   3. exit Electron cleanly.
function stopActiveTask(timeoutMs = 1500) {
    return new Promise((resolve) => {
        let done = false;
        const finish = () => { if (!done) { done = true; resolve(); } };
        try {
            const http = require('http');
            const req = http.request({
                host: '127.0.0.1',
                port: 8932,
                path: '/api/stop',
                method: 'POST',
                headers: { 'Content-Length': 0 }
            }, (res) => {
                res.resume();
                res.on('end', finish);
            });
            req.on('error', finish);
            req.setTimeout(timeoutMs, () => {
                try { req.destroy(); } catch (_) {}
                finish();
            });
            req.end();
            // Belt and braces: never let a hung socket block the user's exit.
            setTimeout(finish, timeoutMs + 150);
        } catch (_) {
            finish();
        }
    });
}

async function shutdownApp({ keepServer = true } = {}) {
    if (shutdownStarted) return;
    shutdownStarted = true;
    isAppQuitting = true;
    keepBackendOnQuit = keepServer;

    // Window vanishes immediately so the UI feels instant
    try { if (mainWindow && !mainWindow.isDestroyed()) mainWindow.hide(); } catch (_) {}

    // Cancel an in-flight task so nothing keeps working headless in the background
    try { await stopActiveTask(); } catch (_) {}

    // Either detaches from the server (keepServer) or kills it (Quit Everything)
    exitPythonProcess();

    for (const win of [mainWindow, wakeWindow]) {
        try { if (win && !win.isDestroyed()) win.destroy(); } catch (_) {}
    }
    try { if (tray && !tray.isDestroyed()) tray.destroy(); } catch (_) {}

    // Hard exit: skips before-quit / will-quit so the backend can never be re-killed
    app.exit(0);
}

function exitPythonProcess() {
    if (keepBackendOnQuit) {
        if (pyProc) {
            try { pyProc.unref(); } catch (_) {}
            pyProc = null;
        }
        return;
    }
    if (pyProc) {
        if (process.platform === 'win32' && pyProc.pid) {
            try {
                const { execSync } = require('child_process');
                execSync(`taskkill /F /T /PID ${pyProc.pid}`, { stdio: 'ignore', windowsHide: true });
            } catch (_) {
                try { pyProc.kill(); } catch (_) {}
            }
        } else {
            try { pyProc.kill(); } catch (_) {}
        }
        pyProc = null;
    }
}

function createWindow () {
    const iconName = process.platform === 'win32' ? 'icon.ico' : 'icon.png';
    const iconPath = path.join(__dirname, 'src', iconName);
    const appIcon = nativeImage.createFromPath(iconPath);
    const isDebugMode = process.argv.includes('--debug') || process.env.TILUX_DEBUG === '1';
    mainWindow = new BrowserWindow({
        width: 1200,
        height: 800,
        minWidth: 900,
        minHeight: 600,
        webPreferences: {
            preload: path.join(__dirname, 'preload.js'),
            nodeIntegration: false,
            contextIsolation: true,
            backgroundThrottling: false,
            devTools: true // Enabled so developer can pass --debug to inspect
        },
        autoHideMenuBar: true,
        title: "Tilux",
        icon: !appIcon.isEmpty() ? appIcon : iconPath
    });

    // Permanently remove window menu bar (prevents File/Edit/View/Help from popping up)
    mainWindow.removeMenu();
    mainWindow.setMenu(null);

    if (!appIcon.isEmpty() && typeof mainWindow.setIcon === 'function') {
        mainWindow.setIcon(appIcon);
    }

    if (isDebugMode) {
        mainWindow.webContents.openDevTools();
    } else {
        // Intercept and block DevTools and view-source keyboard shortcuts in production
        mainWindow.webContents.on('before-input-event', (event, input) => {
            const key = (input.key || '').toLowerCase();
            const isDevToolsShortcut = 
                key === 'f12' ||
                (input.control && input.shift && (key === 'i' || key === 'j' || key === 'c')) ||
                (input.meta && input.alt && (key === 'i' || key === 'j' || key === 'c')) ||
                (input.control && key === 'u');
            
            if (isDevToolsShortcut) {
                event.preventDefault();
            }
        });

        // Failsafe: if DevTools somehow opens, close it immediately
        mainWindow.webContents.on('devtools-opened', () => {
            mainWindow.webContents.closeDevTools();
        });
    }

    // Open external links in system browser
    mainWindow.webContents.setWindowOpenHandler(({ url }) => {
        if (url && (url.startsWith('http:') || url.startsWith('https:'))) {
            shell.openExternal(url);
        }
        return { action: 'deny' };
    });
    
    // Closing the workspace window quits the Electron shell itself.
    // The Python backend is a separate detached service: it stays alive,
    // but any task it is currently running gets cancelled first.
    mainWindow.on('close', (event) => {
        if (shutdownStarted || isAppQuitting) return;
        event.preventDefault();
        shutdownApp({ keepServer: true });
    });

    // Wipe the renderer cache as the window goes away so the next launch is clean
    mainWindow.on('closed', () => {
        try {
            const { session } = require('electron');
            session.defaultSession.clearCache().catch(() => {});
        } catch (_) {}
    });

    mainWindow.on('hide', () => {
        if (mainWindow && !mainWindow.isDestroyed()) {
            try {
                mainWindow.webContents.session.clearCache();
            } catch (_) {}
        }
    });

    // Set a blank background while loading
    mainWindow.loadFile(path.join(__dirname, 'src', 'loading.html'));
}

function createTray() {
    if (tray && !tray.isDestroyed()) return;
    const iconName = process.platform === 'win32' ? 'icon.ico' : 'icon.png';
    const iconPath = path.join(__dirname, 'src', iconName);
    const trayIcon = nativeImage.createFromPath(iconPath);
    tray = new Tray(!trayIcon.isEmpty() ? trayIcon : iconPath);
    tray.setToolTip('Tilux ASM - backend server running in background');

    const contextMenu = Menu.buildFromTemplate([
        {
            label: 'Open Tilux Workspace',
            click: () => {
                if (mainWindow && !mainWindow.isDestroyed()) {
                    mainWindow.show();
                    mainWindow.focus();
                } else {
                    createWindow();
                }
            }
        },
        {
            label: 'Wake Voice Assistant',
            click: () => {
                createWakeWindow(true);
            }
        },
        { type: 'separator' },
        {
            label: 'Close Window (Cancel Task, Server Stays Up)',
            click: () => {
                shutdownApp({ keepServer: true });
            }
        },
        {
            label: 'Quit Everything (Stop Server & Tunnel)',
            click: () => {
                shutdownApp({ keepServer: false });
            }
        }
    ]);

    tray.setContextMenu(contextMenu);
    tray.on('click', () => {
        if (mainWindow && !mainWindow.isDestroyed()) {
            if (mainWindow.isVisible()) {
                mainWindow.focus();
            } else {
                mainWindow.show();
            }
        } else {
            createWindow();
        }
    });
    tray.on('double-click', () => {
        if (mainWindow && !mainWindow.isDestroyed()) {
            mainWindow.show();
            mainWindow.focus();
        }
    });
}

app.whenReady().then(async () => {
    app.setAppUserModelId("com.tilux.asm");
    // Re-assert the process title after Chromium has finished booting
    try { app.setName('TiluxASM'); } catch (_) {}
    try { process.title = 'TiluxASM'; } catch (_) {}
    createTray();

    // Enable background autostart on system boot if packaged
    if (app.isPackaged && typeof app.setLoginItemSettings === 'function') {
        try {
            app.setLoginItemSettings({
                openAtLogin: true,
                openAsHidden: true
            });
        } catch (_) {}
    }
    
    // Proactively request macOS permissions (Microphone & Accessibility) on Mac
    if (process.platform === 'darwin') {
        const { systemPreferences } = require('electron');
        if (systemPreferences && systemPreferences.askForMediaAccess) {
            systemPreferences.askForMediaAccess('microphone').catch(() => {});
        }
    }

    const isWidgetMode = process.argv.includes('--widget');
    if (isWidgetMode) {
        // We still need to call the IPC handler logic we defined below, so we just trigger it internally
        // But the IPC handler doesn't exist until the event is fired, so let's extract the wake window logic
        createWakeWindow();
    } else {
        createWindow();
    }
    
    try {
        await setupAndRunBackend();
        
        // Save the executable path to settings so the pure-background Python daemon 
        // knows how to launch the widget when compiled for Windows/Mac
        let settingsPath;
        if (app.isPackaged) {
            settingsPath = path.join(app.getPath('userData'), 'backend', 'settings.json');
        } else {
            settingsPath = path.join(__dirname, '..', 'settings.json');
        }
        
        if (fs.existsSync(settingsPath)) {
            try {
                const settings = JSON.parse(fs.readFileSync(settingsPath, 'utf8'));
                settings.frontend_executable = app.isPackaged ? process.execPath : 'npm';
                fs.writeFileSync(settingsPath, JSON.stringify(settings, null, 4));
            } catch(e) {}
        }
    } catch (e) {
        console.error("Backend setup failed:", e);
    }

    app.on('activate', () => {
        if (BrowserWindow.getAllWindows().length === 0) {
            createWindow();
        } else if (mainWindow && !mainWindow.isDestroyed()) {
            mainWindow.show();
            mainWindow.focus();
        }
    });
});

app.on('window-all-closed', () => {
    // No windows left -> the Electron shell has nothing to show any more.
    // Route through the normal shutdown so the task is cancelled and the
    // Python backend keeps serving in the background.
    if (!shutdownStarted) shutdownApp({ keepServer: true });
});

app.on('before-quit', (event) => {
    // Any other quit path (Cmd+Q, SIGTERM, OS logout) takes the same graceful
    // route: cancel the active task, keep the backend alive.
    if (shutdownStarted) return;
    event.preventDefault();
    shutdownApp({ keepServer: keepBackendOnQuit });
});

app.on('will-quit', () => {
    // Last-resort hook; shutdownApp() already exited hard via app.exit(0).
    exitPythonProcess();
});

let wakeWindow = null;

function createWakeWindow(showImmediately = true) {
    if (wakeWindow && !wakeWindow.isDestroyed()) {
        if (showImmediately) {
            wakeWindow.show();
            wakeWindow.focus();
        }
        return;
    }

    const iconName = process.platform === 'win32' ? 'icon.ico' : 'icon.png';
    const iconPath = path.join(__dirname, 'src', iconName);
    const appIcon = nativeImage.createFromPath(iconPath);
    
    const winWidth = 400;
    const winHeight = 310;

    // Create a frameless, transparent window with ample headroom for ambient glow
    wakeWindow = new BrowserWindow({
        width: winWidth,
        height: winHeight,
        transparent: true,
        frame: false,
        alwaysOnTop: true,
        hasShadow: false,
        resizable: false,
        show: false,
        icon: !appIcon.isEmpty() ? appIcon : iconPath,
        focusable: true,
        skipTaskbar: true,
        webPreferences: {
            nodeIntegration: false,
            contextIsolation: true,
            devTools: false,
            backgroundThrottling: false
        }
    });

    wakeWindow.removeMenu();
    wakeWindow.setMenu(null);
    wakeWindow.webContents.on('devtools-opened', () => {
        wakeWindow.webContents.closeDevTools();
    });

    wakeWindow.loadFile(path.join(__dirname, 'src', 'wake_popup.html'));
    
    // Position at the bottom center of the screen workArea (Wayland compositors may ignore setBounds)
    try {
        const { screen } = require('electron');
        const primaryDisplay = screen.getPrimaryDisplay();
        const workArea = primaryDisplay.workArea;

        wakeWindow.setBounds({
            x: Math.round(workArea.x + (workArea.width / 2) - (winWidth / 2)),
            y: Math.round(workArea.y + workArea.height - winHeight + 10),
            width: winWidth,
            height: winHeight
        });
    } catch (_) {}

    if (process.platform === 'win32') {
        wakeWindow.setAlwaysOnTop(true, 'screen-saver');
    } else if (process.platform === 'darwin') {
        wakeWindow.setAlwaysOnTop(true, 'floating');
        try {
            wakeWindow.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
        } catch (_) {}
    } else {
        wakeWindow.setAlwaysOnTop(true, 'floating');
    }
    
    if (showImmediately) {
        if (process.platform === 'darwin' && typeof wakeWindow.showInactive === 'function') {
            wakeWindow.showInactive();
        } else {
            wakeWindow.show();
            wakeWindow.focus();
        }
    }
    
    wakeWindow.on('close', () => {
        try {
            const http = require('http');
            const req = http.request({
                hostname: '127.0.0.1',
                port: 8932,
                path: '/api/widget_dismiss',
                method: 'POST'
            });
            req.on('error', () => {});
            req.end();
        } catch(err) {}
    });

    wakeWindow.on('closed', () => {
        wakeWindow = null;
    });
}

ipcMain.on('show-wake-popup', () => {
    createWakeWindow(true);
});

ipcMain.on('hide-wake-popup', () => {
    if (wakeWindow && !wakeWindow.isDestroyed()) {
        wakeWindow.close();
    }
});

ipcMain.on('open-chat-with-prompt', (event, prompt) => {
    if (wakeWindow && !wakeWindow.isDestroyed()) {
        wakeWindow.close();
    }
    if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.show();
        mainWindow.focus();
        mainWindow.webContents.send('auto-send-prompt', prompt);
    }
});

ipcMain.on('show-notification', (event, text) => {
    if (Notification.isSupported()) {
        const iconName = process.platform === 'win32' ? 'icon.ico' : 'icon.png';
        const notif = new Notification({
            title: 'Tilux',
            body: text,
            icon: path.join(__dirname, 'src', iconName)
        });
        notif.on('click', () => {
            if (mainWindow) {
                if (mainWindow.isMinimized()) mainWindow.restore();
                mainWindow.focus();
            }
        });
        notif.show();
    }
});

ipcMain.on('restart-app-and-server', () => {
    console.log('[Tilux] Restarting application and backend server...');
    exitPythonProcess();

    const backendCwd = app.isPackaged ? path.join(app.getPath('userData'), 'backend') : path.join(__dirname, '..');
    const resourcesBackend = path.join(process.resourcesPath || '', 'backend');
    const bundledPython = resolveBundledPython(resourcesBackend);
    const venvPython = process.platform === 'win32'
        ? path.join(backendCwd, 'venv', 'Scripts', 'python.exe')
        : path.join(backendCwd, 'venv', 'bin', 'python3');

    let pyExe = process.platform === 'win32' ? 'python' : 'python3';
    if (app.isPackaged && bundledPython) {
        pyExe = bundledPython;
    } else if (fs.existsSync(venvPython)) {
        pyExe = venvPython;
    }

    const restartScript = path.join(backendCwd, 'restart_server.py');
    const customEnv = buildBackendEnv(backendCwd, resourcesBackend);
    try {
        const { spawn } = require('child_process');
        spawn(pyExe, [restartScript, '--app-dir', backendCwd, '--no-wait'], {
            cwd: backendCwd,
            env: customEnv,
            detached: true,
            stdio: 'ignore',
            windowsHide: true
        }).unref();
    } catch(e) {
        console.error('Error invoking restart script from Electron:', e);
    }

    app.relaunch();
    app.exit(0);
});

ipcMain.handle('get-app-version', () => app.getVersion());

ipcMain.handle('get-boot-failure', () => bootFailure);

function _isAllowedUpdateHost(hostname) {
    const h = String(hostname || '').toLowerCase();
    return h === 'github.com' || h.endsWith('.github.com') || h.endsWith('.githubusercontent.com');
}

function _downloadHttpsWithRedirects(targetUrl, destPartPath, onProgress, redirectsLeft = 5) {
    const https = require('https');
    return new Promise((resolve, reject) => {
        let parsed;
        try {
            parsed = new URL(targetUrl);
        } catch (err) {
            reject(new Error('Invalid update URL'));
            return;
        }
        if (parsed.protocol !== 'https:' || !_isAllowedUpdateHost(parsed.hostname)) {
            reject(new Error('Untrusted update host'));
            return;
        }
        const req = https.get(targetUrl, {
            headers: { 'User-Agent': 'Tilux-ASM-Updater' }
        }, (res) => {
            if ([301, 302, 303, 307, 308].includes(res.statusCode) && res.headers.location) {
                res.resume();
                if (redirectsLeft <= 0) {
                    reject(new Error('Too many redirects'));
                    return;
                }
                const nextUrl = new URL(res.headers.location, targetUrl).toString();
                _downloadHttpsWithRedirects(nextUrl, destPartPath, onProgress, redirectsLeft - 1)
                    .then(resolve)
                    .catch(reject);
                return;
            }
            if (res.statusCode !== 200) {
                res.resume();
                reject(new Error(`Download failed (HTTP ${res.statusCode})`));
                return;
            }
            const ctype = String(res.headers['content-type'] || '').toLowerCase();
            if (ctype.includes('text/html')) {
                res.resume();
                reject(new Error('HTML_RELEASE_PAGE'));
                return;
            }
            const totalBytes = parseInt(res.headers['content-length'] || '0', 10) || 0;
            let received = 0;
            const out = fs.createWriteStream(destPartPath);
            res.on('data', (chunk) => {
                received += chunk.length;
                if (onProgress) onProgress(received, totalBytes);
            });
            res.pipe(out);
            out.on('finish', () => {
                out.close(() => resolve({ received, totalBytes }));
            });
            out.on('error', (err) => {
                try { fs.unlinkSync(destPartPath); } catch (_) {}
                reject(err);
            });
        });
        req.on('error', (err) => reject(err));
        req.setTimeout(30000, () => {
            req.destroy(new Error('Download timed out'));
        });
    });
}

ipcMain.handle('download-and-open-update', async (event, downloadUrl) => {
    try {
        const cleanUrl = String(downloadUrl || '').trim();
        const parsed = new URL(cleanUrl);
        if (parsed.protocol !== 'https:' || !_isAllowedUpdateHost(parsed.hostname)) {
            return { status: 'error', message: 'Untrusted release URL.' };
        }
        const baseNameRaw = path.basename(parsed.pathname || '') || `Tilux-Update-${Date.now()}`;
        const safeName = baseNameRaw.replace(/[^a-zA-Z0-9._-]/g, '_');
        const isBinaryAsset = /\.(exe|dmg|appimage|deb|pacman|zip)$/i.test(safeName);
        if (!isBinaryAsset) {
            await shell.openExternal(cleanUrl);
            return { status: 'opened_browser', message: 'Opened GitHub Release page.' };
        }

        const downloadsDir = app.getPath('downloads');
        const destPath = path.join(downloadsDir, safeName);
        const partPath = destPath + '.part';
        if (fs.existsSync(partPath)) {
            try { fs.unlinkSync(partPath); } catch (_) {}
        }

        await _downloadHttpsWithRedirects(cleanUrl, partPath, (received, total) => {
            const pct = total > 0 ? Math.min(100, Math.round((received / total) * 100)) : null;
            if (mainWindow && !mainWindow.isDestroyed()) {
                mainWindow.webContents.send('update-download-progress', {
                    percent: pct,
                    receivedMB: (received / (1024 * 1024)).toFixed(1),
                    totalMB: total > 0 ? (total / (1024 * 1024)).toFixed(1) : null
                });
            }
        });

        fs.renameSync(partPath, destPath);
        if (process.platform === 'linux' && /\.appimage$/i.test(destPath)) {
            try { fs.chmodSync(destPath, 0o755); } catch (_) {}
        }
        const openErr = await shell.openPath(destPath);
        if (openErr) {
            shell.showItemInFolder(destPath);
            return { status: 'downloaded', path: destPath, message: 'Saved to Downloads folder.' };
        }
        return { status: 'opened_installer', path: destPath };
    } catch (err) {
        if (err && err.message === 'HTML_RELEASE_PAGE') {
            try { await shell.openExternal(String(downloadUrl)); } catch (_) {}
            return { status: 'opened_browser', message: 'Opened release page in browser.' };
        }
        return { status: 'error', message: err.message || 'Update download failed.' };
    }
});

ipcMain.handle('send-otp-email', async (event, { to, purpose }) => {
    try {
        return await sendOtpEmail({ to, purpose });
    } catch (err) {
        return { success: false, error: err.message };
    }
});

ipcMain.handle('verify-otp', async (event, { email, code }) => {
    try {
        return await verifyOtpLocally(email, code);
    } catch (err) {
        return { valid: false, message: err.message };
    }
});

