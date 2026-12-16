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


    const tpl = buildOtpEmail({ code: otp, purpose });


    let previewUrl = null;
    let isTestAccount = false;
    try {
        const iconPath = path.join(__dirname, 'src', 'icon.png');
        const hasIcon = fs.existsSync(iconPath);
        const senderUser = process.env.EMAIL_USER || process.env.SMTP_USER || 'noreply@tilux.ai';
        const mailOptions = {
            from: `"Tilux ASM Security" <${senderUser}>`,
            to: cleanEmail,
            subject: tpl.subject,
            text: tpl.text,
            html: tpl.html,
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


// ---- Transactional email templates (OTP + payment) ----
// Tilux transactional email templates (OTP + payment receipts).
// Plain, human, table-safe. No gradients, no emoji, no marketing lines.
// The logo is attached inline as cid:tilux_logo by the mailer.
const FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif";
const MONO = "ui-monospace,SFMono-Regular,Menlo,Consolas,'Liberation Mono',monospace";

const INK = '#111111';
const MUTED = '#5c6169';
const FAINT = '#8a8f98';
const RULE = '#e7e7e9';
const BOX = '#f6f6f7';

const SIGN_NAME = 'Israel';
const SIGN_BRAND = 'Tilux';

const LOGO_SRC = 'cid:tilux_logo';

function p(text, marginBottom = 14) {
    return `<p style="margin:0 0 ${marginBottom}px 0;font-family:${FONT};font-size:15px;line-height:1.58;color:${MUTED};">${text}</p>`;
}

function shell({ preheader, heading, rows, footer }) {
    return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light">
<meta name="supported-color-schemes" content="light">
<title>${heading}</title>
</head>
<body style="margin:0;padding:0;background:#ffffff;color-scheme:light;">
<div style="display:none;font-size:1px;line-height:1px;max-height:0;max-width:0;opacity:0;overflow:hidden;color:#ffffff;">${preheader}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#ffffff" style="background:#ffffff;">
  <tr>
    <td align="center" style="padding:34px 18px 44px 18px;">
      <table role="presentation" width="560" cellpadding="0" cellspacing="0" border="0" bgcolor="#ffffff" style="width:100%;max-width:560px;background:#ffffff;">
        <tr>
          <td style="padding:0 0 16px 0;">
            <table role="presentation" cellpadding="0" cellspacing="0" border="0">
              <tr>
                <td width="26" height="26" bgcolor="${INK}" style="width:26px;height:26px;background:${INK};border-radius:7px;text-align:center;vertical-align:middle;">
                  <img src="${LOGO_SRC}" width="16" height="16" alt="Tilux" style="display:block;width:16px;height:16px;margin:5px;border:0;outline:none;text-decoration:none;">
                </td>
                <td style="padding:0 0 0 10px;font-family:${FONT};font-size:17px;font-weight:700;letter-spacing:-0.2px;color:${INK};vertical-align:middle;">
                  Tilux
                </td>
              </tr>
            </table>
          </td>
        </tr>
        <tr>
          <td style="border-top:1px solid ${RULE};font-size:0;line-height:0;">&nbsp;</td>
        </tr>
        <tr>
          <td style="padding:26px 0 0 0;">
            <h1 style="margin:0 0 14px 0;font-family:${FONT};font-size:21px;font-weight:600;line-height:1.3;letter-spacing:-0.2px;color:${INK};">${heading}</h1>
            ${rows}
            <p style="margin:30px 0 0 0;font-family:${FONT};font-size:15px;line-height:1.55;color:${INK};">
              ${SIGN_NAME}<br>
              <span style="font-size:14px;color:${FAINT};">${SIGN_BRAND}</span>
            </p>
          </td>
        </tr>
        <tr>
          <td style="padding:30px 0 0 0;">
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
              <tr><td style="border-top:1px solid ${RULE};font-size:0;line-height:0;">&nbsp;</td></tr>
            </table>
            <p style="margin:16px 0 0 0;font-family:${FONT};font-size:12px;line-height:1.6;color:${FAINT};">
              ${footer}
            </p>
          </td>
        </tr>
      </table>
    </td>
  </tr>
</table>
</body>
</html>`;
}

/* ------------------------------------------------------------------ */
/* OTP ----------------------------------------------------------------- */
/* ------------------------------------------------------------------ */

const OTP_COPY = {
    login: {
        heading: 'Sign in to Tilux ASM',
        lead: 'Here is the code to sign in:',
        textLead: 'Your sign-in code',
        subject: (code) => `${code} is your Tilux code`,
        short: 'Sign in to Tilux ASM',
        footer: `You are getting this because this address was used on the Tilux sign-in screen. Reply to this email if you need a hand.`
    },
    reset: {
        heading: 'Reset your Tilux password',
        lead: 'Here is the code to reset your password:',
        textLead: 'Your password reset code',
        subject: (code) => `${code} is your Tilux password reset code`,
        short: 'Reset your Tilux password',
        footer: `You are getting this because a password reset was started for this address. Reply to this email if you need a hand.`
    },
    signup: {
        heading: 'Finish setting up your Tilux account',
        lead: 'Here is the code to confirm your email:',
        textLead: 'Your email confirmation code',
        subject: (code) => `${code} is your Tilux confirmation code`,
        short: 'Confirm your Tilux email',
        footer: `You are getting this because this address was used to create a Tilux account. Reply to this email if you need a hand.`
    }
};

function buildOtpEmail({ code, purpose = 'login' }) {
    const want = String(purpose || 'login').toLowerCase();
    const kind = want === 'reset' ? 'reset'
        : (want === 'login' || want === 'signin' || want === 'sign_in') ? 'login'
        : 'signup';
    const c = OTP_COPY[kind];

    const body = `
      ${p(c.lead, 4)}
      <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:16px 0 16px 0;">
        <tr>
          <td bgcolor="${BOX}" style="background:${BOX};border:1px solid ${RULE};border-radius:10px;padding:15px 16px 15px 24px;font-family:${MONO};font-size:30px;font-weight:600;letter-spacing:9px;color:${INK};">
            ${code}
          </td>
        </tr>
      </table>
      ${p('It works once, and it expires in 10 minutes.', 4)}
      <div style="height:14px;font-size:0;line-height:0;">&nbsp;</div>
      ${p('If you did not ask for this, ignore this email. Nothing has changed on your account, and nobody can get in without that code.', 0)}
    `;

    const html = shell({
        preheader: `${c.short} code ${code}. It expires in 10 minutes.`,
        heading: c.heading,
        rows: body,
        footer: c.footer
    });

    const text = [
        `${c.heading}`,
        '',
        `${c.textLead}: ${code}`,
        '',
        'It works once, and it expires in 10 minutes.',
        '',
        'If you did not ask for this, ignore this email. Nothing has changed on your account.',
        '',
        SIGN_NAME,
        SIGN_BRAND,
        '',
        c.footer
    ].join('\n');

    return { subject: c.subject(code), html, text };
}

/* ------------------------------------------------------------------ */
/* Payments ------------------------------------------------------------ */
/* ------------------------------------------------------------------ */

function money(amount, currency) {
    const cur = (currency || 'USD').toUpperCase();
    const num = Number(amount || 0).toFixed(2);
    return cur === 'USD' ? `$${num}` : `$${num} ${cur}`;
}

function prettyDate(d) {
    const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    const dt = d instanceof Date ? d : new Date(d);
    const pad = (n) => String(n).padStart(2, '0');
    return `${dt.getUTCDate()} ${months[dt.getUTCMonth()]} ${dt.getUTCFullYear()}, ${pad(dt.getUTCHours())}:${pad(dt.getUTCMinutes())} UTC`;
}

function receiptRows(pairs) {
    const rows = pairs.filter(Boolean).map(([k, v, mono]) => `
        <tr>
          <td style="padding:11px 0;border-bottom:1px solid ${RULE};font-family:${FONT};font-size:14px;color:${MUTED};">${k}</td>
          <td align="right" style="padding:11px 0;border-bottom:1px solid ${RULE};font-family:${mono ? MONO : FONT};font-size:${mono ? '13px' : '14px'};color:${INK};font-weight:600;">${v}</td>
        </tr>`).join('');
    return `<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:22px 0 0 0;border-collapse:collapse;">${rows}</table>`;
}

function buildPaymentEmail({
    status = 'successful',
    amount = 10.0,
    currency = 'USD',
    reference = '',
    gateway = 'Paystack',
    customerName = '',
    reason = '',
    date = new Date()
}) {
    const s = (status || '').toLowerCase();
    const isPending = s === 'pending' || s === 'processing';
    const isFailed = s === 'failed' || s === 'error' || s === 'reversed' || s === 'declined';
    const total = money(amount, currency);
    const ref = reference || 'not provided';

    let subject, heading, rows, text, preheader, footer;

    const commonRows = receiptRows([
        ['Amount', total],
        ['Method', gateway],
        ['Reference', ref, true],
        ['Date', prettyDate(date)]
    ]);

    if (isPending) {
        subject = `Payment pending \u00b7 ${total}`;
        heading = 'Your payment is still processing';
        preheader = `${gateway} has not settled the ${total} charge yet.`;
        rows = `${p(`${gateway} has not settled the ${total} charge yet, so your wallet has not been credited. This usually takes a minute or two.`, 0)}
            ${commonRows}
            ${p('We will credit your wallet as soon as it clears. If it has not landed within an hour, just reply to this email and I will sort it out.', 0)}`;
        footer = `You are getting this because a top-up was started on your Tilux account. Reply to this email if anything looks wrong.`;
        text = [
            heading,
            '',
            `${gateway} has not settled the ${total} charge yet, so your wallet has not been credited.`,
            '',
            `Amount: ${total}`,
            `Method: ${gateway}`,
            `Reference: ${ref}`,
            `Date: ${prettyDate(date)}`,
            '',
            'We will credit your wallet as soon as it clears. If it has not landed within an hour, reply to this email.',
            '',
            SIGN_NAME,
            SIGN_BRAND
        ].join('\n');
    } else if (isFailed) {
        subject = `Payment failed \u00b7 ${total}`;
        heading = 'Your payment did not go through';
        preheader = `${total} was not charged. No money left your account.`;
        rows = `${p(reason
                ? `The ${gateway} charge was declined: ${reason}. No money left your account.`
                : `The ${gateway} charge was declined. No money left your account.`, 0)}
            ${commonRows}
            ${p('You can try again from Wallet Top-Up in the app. If it keeps failing, reply to this email and I will look at it with you.', 0)}`;
        footer = `You are getting this because a top-up was attempted on your Tilux account. Reply to this email if anything looks wrong.`;
        text = [
            heading,
            '',
            reason ? `The ${gateway} charge was declined: ${reason}. No money left your account.` : `The ${gateway} charge was declined. No money left your account.`,
            '',
            `Amount: ${total}`,
            `Method: ${gateway}`,
            `Reference: ${ref}`,
            `Date: ${prettyDate(date)}`,
            '',
            'You can try again from Wallet Top-Up in the app.',
            '',
            SIGN_NAME,
            SIGN_BRAND
        ].join('\n');
    } else {
        subject = `Receipt \u00b7 ${total} added to your wallet`;
        heading = 'Payment received';
        preheader = `${total} is in your Tilux wallet.`;
        rows = `${p(`${total} is now in your wallet and ready to spend.`, 0)}
            ${commonRows}
            ${p('A copy is saved under Billing in the app. Reply to this email if you need an invoice or anything changed.', 0)}`;
        footer = `You are getting this because a top-up was completed on your Tilux account. Reply to this email if anything looks wrong.`;
        text = [
            heading,
            '',
            `${total} is now in your wallet and ready to spend.`,
            '',
            `Amount: ${total}`,
            `Method: ${gateway}`,
            `Reference: ${ref}`,
            `Date: ${prettyDate(date)}`,
            '',
            'A copy is saved under Billing in the app.',
            '',
            SIGN_NAME,
            SIGN_BRAND
        ].join('\n');
    }

    const greeting = customerName ? `${p(`Hi ${String(customerName).split(' ')[0]},`, 14)}` : '';

    const html = shell({
        preheader,
        heading,
        rows: `${greeting}${rows}`,
        footer
    });

    return { subject, html, text };
}

// ---- end templates ----

module.exports = {
    sendOtpEmail,
    verifyOtpLocally,
    sanitizeEmailKey
};
