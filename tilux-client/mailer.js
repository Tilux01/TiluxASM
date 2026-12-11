const nodemailer = require('nodemailer');
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

const pendingOtps = new Map();
const OTP_TTL_MS = 10 * 60 * 1000;
const OTP_MAX_ATTEMPTS = 5;
const OTP_RESEND_COOLDOWN_MS = 30 * 1000;

function loadEnvCredentials() {
    let electronUserData = '';
    try {
        const { app } = require('electron');
        if (app && app.getPath) electronUserData = app.getPath('userData');
    } catch (_) {}

    const envPaths = [
        path.join(__dirname, '..', '.env'),
        path.join(process.cwd(), '.env'),
        path.join(__dirname, '.env'),
        process.resourcesPath ? path.join(process.resourcesPath, '.env') : '',
        process.resourcesPath ? path.join(process.resourcesPath, 'backend', '.env') : '',
        electronUserData ? path.join(electronUserData, '.env') : '',
        electronUserData ? path.join(electronUserData, 'backend', '.env') : ''
    ].filter(Boolean);

    for (const p of envPaths) {
        if (fs.existsSync(p)) {
            try {
                const lines = fs.readFileSync(p, 'utf8').split('\n');
                for (const line of lines) {
                    const match = line.match(/^\s*([\w.-]+)\s*=\s*(.*)?\s*$/);
                    if (match) {
                        const key = match[1];
                        let val = (match[2] || '').trim();
                        if (val.startsWith('"') && val.endsWith('"')) val = val.slice(1, -1);
                        if (val.startsWith("'") && val.endsWith("'")) val = val.slice(1, -1);
                        if (process.env[key] === undefined) {
                            process.env[key] = val;
                        }
                    }
                }
            } catch (_) {}
        }
    }
}
loadEnvCredentials();

function sanitizeEmailKey(email) {
    return (email || '').toLowerCase().trim().replace(/[^a-z0-9]/g, '_');
}

function hashOtp(otp, salt) {
    return crypto.createHash('sha256').update(`${salt}:${String(otp).trim()}`).digest('hex');
}

function storeOtpLocally(email, otp, purpose) {
    const key = (email || '').toLowerCase().trim();
    const now = Date.now();
    const salt = crypto.randomBytes(16).toString('hex');
    pendingOtps.set(key, {
        hash: hashOtp(otp, salt),
        salt,
        purpose: purpose || 'verification',
        createdAt: now,
        expiresAt: now + OTP_TTL_MS,
        attempts: 0
    });
}

async function getTransporter() {
    loadEnvCredentials();
    const user = (process.env.EMAIL_USER || process.env.SMTP_USER || '').trim();
    const rawPass = process.env.EMAIL_PASS || process.env.SMTP_PASS || '';
    const pass = rawPass.replace(/\s+/g, '').trim();
    const host = process.env.SMTP_HOST;
    const port = process.env.SMTP_PORT ? parseInt(process.env.SMTP_PORT, 10) : 587;

    if (user && pass) {
        if (host) {
            return nodemailer.createTransport({
                host: host,
                port: port,
                secure: port === 465,
                auth: { user, pass }
            });
        }
        return nodemailer.createTransport({
            service: 'gmail',
            auth: { user, pass }
        });
    }

    if (process.env.TILUX_ALLOW_TEST_MAILER === '1') {
        try {
            const testAccount = await nodemailer.createTestAccount();
            return nodemailer.createTransport({
                host: 'smtp.ethereal.email',
                port: 587,
                secure: false,
                auth: {
                    user: testAccount.user,
                    pass: testAccount.pass
                }
            });
        } catch (_) {}
    }
    return null;
}

async function sendOtpEmail({ to, purpose = 'signup' }) {
    const cleanEmail = (to || '').toLowerCase().trim();
    if (!cleanEmail || !cleanEmail.includes('@')) {
        throw new Error('Valid recipient email address is required.');
    }

    const existing = pendingOtps.get(cleanEmail);
    if (existing && (Date.now() - existing.createdAt) < OTP_RESEND_COOLDOWN_MS) {
        const waitSec = Math.ceil((OTP_RESEND_COOLDOWN_MS - (Date.now() - existing.createdAt)) / 1000);
        return { success: false, error: `Please wait ${waitSec}s before requesting a new code.` };
    }

    // 1. Try Proxy Server First
    const proxyUrl = (process.env.TILUX_PROXY_URL || 'https://tilux-proxy.vercel.app').replace(/\/$/, '');
    try {
        const resp = await fetch(`${proxyUrl}/api/v1/auth/send_otp`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email: cleanEmail, purpose: purpose })
        });
        if (resp.ok) {
            const data = await resp.json();
            if (data && data.success) {
                return {
                    success: true,
                    email: cleanEmail,
                    via: 'proxy'
                };
            }
        }
    } catch (_) {}

    // 2. Local Fallback: Generate CSPRNG 6-digit OTP and store hashed in-memory only
    const transporter = await getTransporter();
    if (!transporter) {
        return {
            success: false,
            error: 'Verification email service is unavailable. Please configure SMTP or try again later.'
        };
    }

    const otp = crypto.randomInt(100000, 1000000).toString();
    storeOtpLocally(cleanEmail, otp, purpose);

    const actionLabel = purpose === 'login' ? 'Sign In' : (purpose === 'reset' ? 'Password Reset' : 'Account Registration');
    const digits = otp.split('');
    const digitCells = digits.map(d => `<td align="center" width="46" height="52" style="background: #141122; border: 1px solid rgba(168, 85, 247, 0.45); border-radius: 12px; font-size: 28px; font-weight: 800; color: #ffffff; font-family: 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace; box-shadow: 0 4px 14px rgba(124, 58, 237, 0.20);">${d}</td>`).join('');

    const html = `
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1.0">
      <title>Your Tilux Verification Code</title>
    </head>
    <body style="margin: 0; padding: 32px 12px; background-color: #07060a; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Inter', Helvetica, Arial, sans-serif; color: #ffffff;">
      <table width="100%" border="0" cellspacing="0" cellpadding="0" style="background-color: #07060a;">
        <tr>
          <td align="center">
            <table width="100%" border="0" cellspacing="0" cellpadding="0" style="max-width: 520px; background-color: #0c0a12; border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 28px; overflow: hidden; box-shadow: 0 30px 80px rgba(0, 0, 0, 0.9), 0 0 50px rgba(124, 58, 237, 0.18);">
              <tr>
                <td style="background: linear-gradient(145deg, #a855f7 0%, #7c3aed 40%, #3b0764 75%, #0f0728 100%); padding: 36px 30px; border-radius: 24px; margin: 8px;">
                  <table border="0" cellspacing="0" cellpadding="0" style="margin-bottom: 22px;">
                    <tr>
                      <td style="vertical-align: middle; padding-right: 8px;">
                        <img src="cid:tilux_logo" width="24" height="24" style="display: block; width: 24px; height: 24px; border-radius: 5px; object-fit: contain;" alt="Tilux" />
                      </td>
                      <td style="vertical-align: middle; font-size: 16px; font-weight: 700; color: #ffffff; letter-spacing: -0.3px;">
                        Tilux
                      </td>
                    </tr>
                  </table>
                  <h1 style="margin: 0 0 8px 0; font-size: 26px; font-weight: 700; color: #ffffff; letter-spacing: -0.5px;">Get Started with Us</h1>
                  <p style="margin: 0 0 24px 0; font-size: 13px; color: rgba(255, 255, 255, 0.80); line-height: 1.5; max-width: 380px;">
                    Complete these easy steps to register your desktop AI account.
                  </p>
                  <table width="100%" border="0" cellspacing="0" cellpadding="0">
                    <tr>
                      <td style="padding-bottom: 8px;">
                        <div style="background: rgba(255, 255, 255, 0.12); border: 1px solid rgba(255, 255, 255, 0.10); border-radius: 999px; padding: 8px 14px; font-size: 12px; font-weight: 500; color: rgba(255, 255, 255, 0.75);">
                          <span style="display: inline-block; width: 18px; height: 18px; border-radius: 50%; background: rgba(255, 255, 255, 0.20); color: #ffffff; text-align: center; line-height: 18px; font-size: 10px; font-weight: 700; margin-right: 8px;">1</span>
                          Sign up your account
                        </div>
                      </td>
                    </tr>
                    <tr>
                      <td style="padding-bottom: 8px;">
                        <div style="background: #ffffff; border: 1px solid #ffffff; border-radius: 999px; padding: 8px 14px; font-size: 12px; font-weight: 700; color: #000000; box-shadow: 0 4px 18px rgba(0, 0, 0, 0.18);">
                          <span style="display: inline-block; width: 18px; height: 18px; border-radius: 50%; background: #000000; color: #ffffff; text-align: center; line-height: 18px; font-size: 10px; font-weight: 700; margin-right: 8px;">2</span>
                          Verify email code &nbsp;<span style="background: #a855f7; color: #ffffff; font-size: 10px; padding: 2px 7px; border-radius: 999px; font-weight: 600;">CURRENT</span>
                        </div>
                      </td>
                    </tr>
                    <tr>
                      <td>
                        <div style="background: rgba(255, 255, 255, 0.12); border: 1px solid rgba(255, 255, 255, 0.10); border-radius: 999px; padding: 8px 14px; font-size: 12px; font-weight: 500; color: rgba(255, 255, 255, 0.75);">
                          <span style="display: inline-block; width: 18px; height: 18px; border-radius: 50%; background: rgba(255, 255, 255, 0.20); color: #ffffff; text-align: center; line-height: 18px; font-size: 10px; font-weight: 700; margin-right: 8px;">3</span>
                          Set up your workspace
                        </div>
                      </td>
                    </tr>
                  </table>
                </td>
              </tr>

              <tr>
                <td style="padding: 34px 30px;">
                  <h2 style="margin: 0 0 6px 0; font-size: 20px; font-weight: 700; color: #ffffff; letter-spacing: -0.3px;">Verification Code</h2>
                  <p style="margin: 0 0 22px 0; font-size: 14px; color: rgba(255, 255, 255, 0.65); line-height: 1.5;">
                    Enter this 6-digit one-time code to complete your security verification for <strong style="color: #ffffff;">${actionLabel}</strong>:
                  </p>

                  <table align="center" border="0" cellspacing="6" cellpadding="0" style="margin: 20px auto;">
                    <tr>
                      ${digitCells}
                    </tr>
                  </table>

                  <table align="center" border="0" cellspacing="0" cellpadding="0" style="margin: 18px auto 24px auto;">
                    <tr>
                      <td align="center">
                        <div style="display: inline-block; background: rgba(168, 85, 247, 0.12); border: 1px solid rgba(168, 85, 247, 0.35); border-radius: 999px; padding: 6px 14px; font-size: 12px; font-weight: 600; color: #c084fc;">
                          Code expires in 10 minutes
                        </div>
                      </td>
                    </tr>
                  </table>

                  <p style="margin: 0 0 16px 0; font-size: 12px; color: rgba(255, 255, 255, 0.45); line-height: 1.5; text-align: center;">
                    If you did not request this verification code, please ignore this email or check your workspace security settings.
                  </p>

                  <div style="height: 1px; background: rgba(255, 255, 255, 0.08); margin: 24px 0 18px 0;"></div>

                  <div style="font-size: 11px; color: rgba(255, 255, 255, 0.35); text-align: center; line-height: 1.6;">
                    Tilux ASM &bull; The Autonomous Desktop AI Assistant<br>
                    Protected with 256-bit encryption &bull; Real-time AI Automation
                  </div>
                </td>
              </tr>
            </table>
          </td>
        </tr>
      </table>
    </body>
    </html>
    `;

    let previewUrl = null;
    let isTestAccount = false;
    try {
        const iconPath = path.join(__dirname, 'src', 'icon.png');
        const hasIcon = fs.existsSync(iconPath);
        const senderUser = process.env.EMAIL_USER || process.env.SMTP_USER || 'noreply@tilux.ai';
        const mailOptions = {
            from: `"Tilux ASM Security" <${senderUser}>`,
            to: cleanEmail,
            subject: `${otp} is your Tilux ASM verification code`,
            text: `Your Tilux ASM ${actionLabel} verification code is: ${otp}. It expires in 10 minutes.`,
            html: html,
            attachments: hasIcon ? [
                {
                    filename: 'icon.png',
                    path: iconPath,
                    cid: 'tilux_logo'
                }
            ] : []
        };
        const info = await transporter.sendMail(mailOptions);
        previewUrl = nodemailer.getTestMessageUrl(info);
        if (previewUrl) {
            isTestAccount = true;
        }
    } catch (mailErr) {
        pendingOtps.delete(cleanEmail);
        return { success: false, error: `Failed to send verification email: ${mailErr.message}` };
    }

    const res = {
        success: true,
        email: cleanEmail,
        isTestAccount: isTestAccount
    };
    if (isTestAccount) {
        res.otp = otp;
        res.previewUrl = previewUrl;
    }
    return res;
}

async function verifyOtpLocally(email, enteredCode) {
    const cleanEmail = (email || '').toLowerCase().trim();
    const cleanCode = String(enteredCode || '').trim();
    if (!cleanEmail || !cleanCode) {
        return { valid: false, message: 'Email and verification code are required.' };
    }

    const proxyUrl = (process.env.TILUX_PROXY_URL || 'https://tilux-proxy.vercel.app').replace(/\/$/, '');
    try {
        const resp = await fetch(`${proxyUrl}/api/v1/auth/verify_otp`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email: cleanEmail, code: cleanCode })
        });
        if (resp.ok) {
            const data = await resp.json();
            if (data && data.valid !== undefined) {
                return data;
            }
        }
    } catch (_) {}

    const record = pendingOtps.get(cleanEmail);
    if (!record) {
        return { valid: false, message: 'No verification code found or expired. Please request a new one.' };
    }

    if (Date.now() > record.expiresAt) {
        pendingOtps.delete(cleanEmail);
        return { valid: false, message: 'Verification code has expired. Please request a new code.' };
    }

    if (record.attempts >= OTP_MAX_ATTEMPTS) {
        pendingOtps.delete(cleanEmail);
        return { valid: false, message: 'Too many failed attempts. Please request a new verification code.' };
    }

    const expectedBuf = Buffer.from(record.hash, 'hex');
    const actualBuf = Buffer.from(hashOtp(cleanCode, record.salt), 'hex');
    if (expectedBuf.length === actualBuf.length && crypto.timingSafeEqual(expectedBuf, actualBuf)) {
        pendingOtps.delete(cleanEmail);
        return { valid: true };
    }

    record.attempts += 1;
    return { valid: false, message: 'Incorrect verification code. Please check and try again.' };
}

module.exports = {
    sendOtpEmail,
    verifyOtpLocally,
    sanitizeEmailKey
};
