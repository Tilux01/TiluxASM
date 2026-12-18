const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('electronAPI', {
    showNotification: (text) => ipcRenderer.send('show-notification', text),
    showWakePopup: () => ipcRenderer.send('show-wake-popup'),
    hideWakePopup: () => ipcRenderer.send('hide-wake-popup'),
    openChatWithPrompt: (prompt) => ipcRenderer.send('open-chat-with-prompt', prompt),
    restartAppAndServer: () => ipcRenderer.send('restart-app-and-server'),
    getAppVersion: () => ipcRenderer.invoke('get-app-version'),
    getBootFailure: () => ipcRenderer.invoke('get-boot-failure'),
    onBackendBootFailure: (callback) => {
        if (typeof callback === 'function') {
            ipcRenderer.on('backend-boot-failure', (_event, payload) => callback(payload));
        }
    },
    downloadAndOpenUpdate: (url) => ipcRenderer.invoke('download-and-open-update', url),
    onUpdateDownloadProgress: (callback) => {
        if (typeof callback === 'function') {
            ipcRenderer.on('update-download-progress', (_event, payload) => callback(payload));
        }
    },
    sendOtpEmail: (to, purpose) => ipcRenderer.invoke('send-otp-email', { to, purpose }),
    verifyOtp: (email, code) => ipcRenderer.invoke('verify-otp', { email, code }),
    onInstallationStatus: (callback) => {
        if (typeof callback === 'function') {
            ipcRenderer.on('installation-status', (_event, text) => callback(text));
        }
    },
    onAutoSendPrompt: (callback) => {
        if (typeof callback === 'function') {
            ipcRenderer.on('auto-send-prompt', (_event, prompt) => callback(prompt));
        }
    }
});
