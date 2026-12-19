let selectedFiles = [];

let selectedTopupAmount = 1;
let selectedGatewayName = 'paystack';
let currentBillingData = null;
const _activePreviewBlobUrls = [];
const _activeChatBlobUrls = [];

function revokeBlobList(list) {
    while (list.length > 0) {
        const url = list.pop();
        try { URL.revokeObjectURL(url); } catch (_) {}
    }
}

window.showTiluxConfirm = function(message, title = 'Confirm Action') {
    return new Promise((resolve) => {
        const modal = document.getElementById('tiluxConfirmModal');
        const titleEl = document.getElementById('tiluxConfirmTitle');
        const msgEl = document.getElementById('tiluxConfirmMessage');
        const okBtn = document.getElementById('tiluxConfirmOkBtn');
        const cancelBtn = document.getElementById('tiluxConfirmCancelBtn');

        if (!modal || !okBtn || !cancelBtn) {
            resolve(window.confirm(message));
            return;
        }
        if (titleEl) titleEl.textContent = title;
        if (msgEl) msgEl.textContent = message;
        modal.classList.remove('hidden');

        const cleanup = (result) => {
            modal.classList.add('hidden');
            okBtn.removeEventListener('click', onOk);
            cancelBtn.removeEventListener('click', onCancel);
            modal.removeEventListener('click', onBackdrop);
            resolve(result);
        };
        const onOk = () => cleanup(true);
        const onCancel = () => cleanup(false);
        const onBackdrop = (e) => {
            if (e.target === modal) cleanup(false);
        };
        okBtn.addEventListener('click', onOk);
        cancelBtn.addEventListener('click', onCancel);
        modal.addEventListener('click', onBackdrop);
    });
};

function escapeHtml(str) {
    return String(str ?? '').replace(/[&<>"']/g, (ch) => ({
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;'
    }[ch]));
}

function sanitizeRenderedHtml(htmlStr) {
    const tpl = document.createElement('template');
    tpl.innerHTML = String(htmlStr || '');
    const blockedTags = new Set(['SCRIPT', 'IFRAME', 'OBJECT', 'EMBED', 'STYLE', 'LINK', 'META', 'BASE', 'FORM']);
    tpl.content.querySelectorAll('*').forEach((el) => {
        if (blockedTags.has(el.tagName)) {
            el.remove();
            return;
        }
        Array.from(el.attributes).forEach((attr) => {
            const name = attr.name.toLowerCase();
            const val = (attr.value || '').trim();
            if (name.startsWith('on') || name === 'srcdoc') {
                el.removeAttribute(attr.name);
            } else if ((name === 'href' || name === 'src' || name === 'action') && /^(?:javascript|vbscript|data\s*:\s*text\/html)/i.test(val)) {
                el.removeAttribute(attr.name);
            }
        });
    });
    return tpl.innerHTML;
}

if (typeof io !== 'undefined') {
    try {
        const socket = io('http://127.0.0.1:8932', {
            transports: ['polling', 'websocket'],
            reconnection: true,
            reconnectionAttempts: Infinity,
            reconnectionDelay: 1000,
            reconnectionDelayMax: 4000,
            timeout: 15000
        });
        window.socket = socket;
        socket.on('connect', () => {
            try {
                if (typeof loadSystemNotices === 'function') loadSystemNotices(false);
                if (typeof updateDesktopBillingStatus === 'function') updateDesktopBillingStatus();
            } catch (_) {}
        });
        socket.on('disconnect', () => {
            // Reconnection runs automatically; HTTP /api/status fallback handles live updates in the interim
        });
        socket.on('connect_error', () => {});
        window.addEventListener('online', () => {
            if (!socket.connected) {
                try { socket.connect(); } catch (_) {}
            }
        });
        window.addEventListener('focus', () => {
            if (!socket.connected) {
                try { socket.connect(); } catch (_) {}
            }
        });
        socket.on('token_usage_update', (data) => {
            updateWalletModalUI(data);
        });
        socket.on('system_notices_update', (summary) => {
            if (typeof window.renderSystemNoticesUI === 'function') {
                window.renderSystemNoticesUI(summary);
            }
        });
        socket.on('agent_events', (data) => {
            if (data && data.events && window._activeDesktopAiMessage) {
                window._activeDesktopAiMessage.updateEvents(data.events);
            }
        });
        socket.on('agent_token', (data) => {
            if (!data || typeof data.text !== 'string') return;
            if (window._activeDesktopAiMessage && typeof window._activeDesktopAiMessage.setStreamingText === 'function') {
                if (typeof currentSessionId === 'undefined' || !currentSessionId || !data.session_id || data.session_id === currentSessionId) {
                    window._activeDesktopAiMessage.setStreamingText(data.text);
                }
            }
        });
        socket.on('agent_plan', (data) => {
            if (!data || !Array.isArray(data.steps)) return;
            if (typeof window.renderPlanDialogue === 'function') {
                window.renderPlanDialogue(data.steps, data.session_id || null);
            }
        });
        socket.on('wake_word_detected', () => {
            try { socket.emit('ack_wake_word', {}); } catch (_) {}
            if (window.electronAPI && window.electronAPI.showWakePopup) {
                window.electronAPI.showWakePopup();
            }
        });
        socket.on('open_chat_with_prompt', (data) => {
            if (!data || !data.prompt) return;
            try { socket.emit('ack_wake_word', { clear_open_chat: true }); } catch (_) {}
            if (window.electronAPI && window.electronAPI.openChatWithPrompt) {
                window.electronAPI.openChatWithPrompt(data.prompt);
            }
            const field = document.getElementById('user-input') || document.getElementById('chatInput');
            if (field) field.value = data.prompt;
            if (typeof window._dispatchDesktopChatText === 'function') {
                window._dispatchDesktopChatText(data.prompt);
            }
        });
    } catch(e) {}
}

let _planAutoHideTimer = null;
let _planDialogueCollapsed = false;
let _planShowAllSteps = false;
let _lastPlanSteps = [];
let _lastPlanSessionId = null;

function _planStepColor(status) {
    switch (status) {
        case 'done': return '#8b5cf6';
        case 'in_progress': return '#d8ba7a';
        case 'failed': return '#ef4444';
        case 'skipped': return '#64748b';
        default: return 'rgba(216, 186, 122, 0.38)';
    }
}

function _planSegmentBackground(fromStatus, toStatus) {
    const c1 = _planStepColor(fromStatus);
    const c2 = _planStepColor(toStatus);
    if (c1 === c2) return c1;
    return `linear-gradient(180deg, ${c1} 0%, ${c2} 100%)`;
}

function _planStepMeta(status) {
    switch (status) {
        case 'done':
            return { icon: 'fa-solid fa-circle-check', text: 'Completed', cls: 'is-done' };
        case 'in_progress':
            return { icon: 'fa-solid fa-bolt', text: 'In progress', cls: 'is-active' };
        case 'failed':
            return { icon: 'fa-solid fa-circle-exclamation', text: 'Needs attention', cls: 'is-failed' };
        case 'skipped':
            return { icon: 'fa-solid fa-forward-step', text: 'Skipped', cls: 'is-skipped' };
        default:
            return { icon: 'fa-regular fa-clock', text: 'Pending', cls: 'is-pending' };
    }
}

window.togglePlanShowAll = function() {
    _planShowAllSteps = !_planShowAllSteps;
    if (_lastPlanSteps.length > 0) {
        window.renderPlanDialogue(_lastPlanSteps, _lastPlanSessionId);
    }
};

window.togglePlanCollapse = function() {
    const dlg = document.getElementById('plan-dialogue');
    const icon = document.getElementById('plan-collapse-icon');
    if (!dlg) return;
    _planDialogueCollapsed = !_planDialogueCollapsed;
    dlg.classList.toggle('is-collapsed', _planDialogueCollapsed);
    if (icon) {
        icon.className = _planDialogueCollapsed ? 'fa-solid fa-chevron-down' : 'fa-solid fa-chevron-up';
    }
};

window.renderPlanDialogue = function(steps, sessionId = null) {
    const dlg = document.getElementById('plan-dialogue');
    const stepperEl = document.getElementById('plan-stepper-row');
    const listEl = document.getElementById('plan-steps-list');
    const footerBtn = document.getElementById('plan-footer-btn');
    const badgeEl = document.getElementById('plan-count-badge');
    const fillEl = document.getElementById('plan-progress-fill');
    if (!dlg || !listEl) return;

    if (sessionId && typeof currentSessionId !== 'undefined' && currentSessionId && sessionId !== currentSessionId) {
        return;
    }

    if (_planAutoHideTimer) {
        clearTimeout(_planAutoHideTimer);
        _planAutoHideTimer = null;
    }

    const items = Array.isArray(steps) ? steps.filter(s => s && typeof s === 'object' && String(s.title || '').trim()) : [];
    const settingsView = document.getElementById('settings-view');
    const isSettingsVisible = settingsView && settingsView.style.display === 'block';

    if (items.length === 0 || isSettingsVisible) {
        dlg.classList.remove('is-open');
        dlg.setAttribute('aria-hidden', 'true');
        if (items.length === 0) {
            _lastPlanSteps = [];
            _lastPlanSessionId = null;
            _planShowAllSteps = false;
            listEl.innerHTML = '';
            if (stepperEl) stepperEl.innerHTML = '';
            if (footerBtn) footerBtn.classList.add('hidden');
            _planDialogueCollapsed = false;
            dlg.classList.remove('is-collapsed');
            const cIcon = document.getElementById('plan-collapse-icon');
            if (cIcon) cIcon.className = 'fa-solid fa-chevron-up';
        }
        return;
    }

    _lastPlanSteps = items;
    _lastPlanSessionId = sessionId;

    let doneCount = 0;
    let activeOrPending = 0;
    let failedCount = 0;
    let activeIdx = -1;
    let firstPendingIdx = -1;
    let firstFailedIdx = -1;

    const normalized = items.map((step, idx) => {
        const st = String(step.status || 'pending').toLowerCase();
        const isDone = st === 'done' || st === 'skipped';
        if (isDone) doneCount += 1;
        else if (st === 'failed') {
            failedCount += 1;
            if (firstFailedIdx === -1) firstFailedIdx = idx;
        } else {
            activeOrPending += 1;
            if (st === 'in_progress' && activeIdx === -1) activeIdx = idx;
            if (st === 'pending' && firstPendingIdx === -1) firstPendingIdx = idx;
        }
        return { title: String(step.title || ''), detail: step.detail ? String(step.detail) : '', status: st, index: idx };
    });

    const focusIdx = activeIdx !== -1
        ? activeIdx
        : (firstFailedIdx !== -1 ? firstFailedIdx : (firstPendingIdx !== -1 ? firstPendingIdx : normalized.length - 1));

    // Render top horizontal pill stepper (max 6 pills centered on active step)
    if (stepperEl) {
        stepperEl.innerHTML = '';
        const maxPills = 6;
        let pillStart = 0;
        let pillEnd = normalized.length;
        if (normalized.length > maxPills) {
            pillStart = Math.max(0, Math.min(normalized.length - maxPills, focusIdx - 2));
            pillEnd = pillStart + maxPills;
        }

        for (let i = pillStart; i < pillEnd; i++) {
            const st = normalized[i].status;
            const isFocus = i === focusIdx && (st === 'in_progress' || st === 'failed' || (activeIdx === -1 && firstPendingIdx === i));
            const pill = document.createElement('span');
            pill.className = `plan-pill is-${st}` + (isFocus ? ' is-current' : '');

            if (isFocus) {
                pill.textContent = `STEP ${i + 1}`;
            } else if (st === 'done') {
                const ic = document.createElement('i');
                ic.className = 'fa-solid fa-check';
                pill.appendChild(ic);
            } else if (st === 'failed') {
                const ic = document.createElement('i');
                ic.className = 'fa-solid fa-xmark';
                pill.appendChild(ic);
            } else if (st === 'skipped') {
                const ic = document.createElement('i');
                ic.className = 'fa-solid fa-minus';
                pill.appendChild(ic);
            } else {
                pill.textContent = String(i + 1);
            }
            stepperEl.appendChild(pill);
        }
    }

    // Window vertical timeline to 5 steps by default (matching "+N additional steps")
    const maxVisible = 5;
    let visible = normalized;
    if (!_planShowAllSteps && normalized.length > maxVisible) {
        const winStart = Math.max(0, Math.min(normalized.length - maxVisible, focusIdx - 3));
        visible = normalized.slice(winStart, winStart + maxVisible);
    }

    listEl.innerHTML = '';
    visible.forEach((step, idx) => {
        const st = step.status;
        const li = document.createElement('li');
        li.className = `plan-step-item is-${st}`
            + (st === 'in_progress' ? ' is-active' : '')
            + (idx === 0 ? ' is-first' : '')
            + (idx === visible.length - 1 ? ' is-last' : '');

        if (idx > 0) {
            li.style.setProperty('--rail-top', _planSegmentBackground(visible[idx - 1].status, st));
        }
        if (idx < visible.length - 1) {
            li.style.setProperty('--rail-bot', _planSegmentBackground(st, visible[idx + 1].status));
        }

        const rail = document.createElement('div');
        rail.className = 'plan-step-rail';

        const node = document.createElement('span');
        node.className = 'plan-node';
        if (st === 'done') {
            const checkIcon = document.createElement('i');
            checkIcon.className = 'fa-solid fa-check';
            node.appendChild(checkIcon);
        } else if (st === 'failed') {
            const errIcon = document.createElement('i');
            errIcon.className = 'fa-solid fa-xmark';
            node.appendChild(errIcon);
        } else if (st === 'skipped') {
            const skipIcon = document.createElement('i');
            skipIcon.className = 'fa-solid fa-minus';
            node.appendChild(skipIcon);
        }
        rail.appendChild(node);

        const body = document.createElement('div');
        body.className = 'plan-step-body';

        const label = document.createElement('div');
        label.className = 'plan-step-title';
        label.textContent = step.title;
        body.appendChild(label);

        const metaInfo = _planStepMeta(st);
        const meta = document.createElement('div');
        meta.className = `plan-step-meta ${metaInfo.cls}`;
        const metaIcon = document.createElement('i');
        metaIcon.className = metaInfo.icon;
        const metaText = document.createElement('span');
        metaText.textContent = step.detail || metaInfo.text;
        meta.appendChild(metaIcon);
        meta.appendChild(metaText);
        body.appendChild(meta);

        const chevron = document.createElement('i');
        chevron.className = 'fa-solid fa-chevron-right plan-step-chevron';

        li.appendChild(rail);
        li.appendChild(body);
        li.appendChild(chevron);
        if (normalized.length > maxVisible) {
            li.onclick = window.togglePlanShowAll;
        }
        listEl.appendChild(li);
    });

    if (footerBtn) {
        const remaining = normalized.length - visible.length;
        if (normalized.length > maxVisible) {
            footerBtn.classList.remove('hidden');
            footerBtn.textContent = _planShowAllSteps
                ? 'Show fewer steps'
                : `+${remaining} additional step${remaining === 1 ? '' : 's'}`;
        } else {
            footerBtn.classList.add('hidden');
            footerBtn.textContent = '';
        }
    }

    const pct = Math.round((doneCount / normalized.length) * 100);
    const allCompleted = activeOrPending === 0 && failedCount === 0;
    const endedWithFailure = activeOrPending === 0 && failedCount > 0;

    if (fillEl) {
        fillEl.style.width = `${pct}%`;
        fillEl.classList.toggle('is-complete', allCompleted);
    }
    if (badgeEl) {
        badgeEl.textContent = allCompleted ? 'Done ✓' : `${doneCount}/${normalized.length}`;
        badgeEl.classList.toggle('is-complete', allCompleted);
    }

    dlg.classList.add('is-open');
    dlg.setAttribute('aria-hidden', 'false');

    // Keep finished checklist briefly so the user sees the final tick-off, then retract cleanly
    if (allCompleted) {
        _planAutoHideTimer = setTimeout(() => {
            dlg.classList.remove('is-open');
            dlg.setAttribute('aria-hidden', 'true');
            _planAutoHideTimer = null;
        }, 1600);
    } else if (endedWithFailure) {
        _planAutoHideTimer = setTimeout(() => {
            dlg.classList.remove('is-open');
            dlg.setAttribute('aria-hidden', 'true');
            _planAutoHideTimer = null;
        }, 4500);
    }
};

function openWalletModal() {
    const modal = document.getElementById('walletModal');
    if (modal) modal.classList.remove('hidden');
    const verifyBtn = document.getElementById('btnManualVerifyPay');
    if (verifyBtn) {
        verifyBtn.style.display = window._pendingPaymentRef ? 'flex' : 'none';
    }
    fetchBillingData();
}

function closeWalletModal() {
    const modal = document.getElementById('walletModal');
    if (modal) modal.classList.add('hidden');
}

function closeWalletModalOnOverlay(e) {
    if (e.target.id === 'walletModal') closeWalletModal();
}

function selectTopupAmount(amt, btnEl) {
    selectedTopupAmount = amt;
    document.querySelectorAll('.preset-btn').forEach(b => b.classList.remove('active'));
    if (btnEl) btnEl.classList.add('active');
    const customInput = document.getElementById('customAmountInput');
    if (customInput) customInput.value = '';
    updatePayButtonText();
}

function onCustomAmountInput(inputEl) {
    const val = parseFloat(inputEl.value);
    if (val > 0) {
        selectedTopupAmount = val;
        document.querySelectorAll('.preset-btn').forEach(b => b.classList.remove('active'));
    }
    updatePayButtonText();
}

function selectGateway(gw) {
    selectedGatewayName = gw;
    document.querySelectorAll('.gateway-card').forEach(c => c.classList.remove('active'));
    const target = document.getElementById(`gw-${gw}`);
    if (target) target.classList.add('active');
    updatePayButtonText();
}

function updatePayButtonText() {
    const btnText = document.getElementById('btnPayText');
    if (btnText) {
        btnText.textContent = `Proceed to Paystack ($${Number(selectedTopupAmount).toFixed(2)} USD)`;
    }
}

function updateWalletModalUI(data) {
    if (!data) return;
    currentBillingData = data;

    const billingTrialText = document.getElementById('billingTrialText') || document.getElementById('desktopBillingTrialText');
    const billingTokenText = document.getElementById('billingTokenText') || document.getElementById('desktopBillingTokenText');
    const totalTokens = data.total_tokens || 0;
    const formattedTokens = totalTokens >= 1000 ? (totalTokens / 1000).toFixed(1) + 'k' : totalTokens;

    if (billingTokenText) billingTokenText.textContent = `${formattedTokens} tok`;
    
    if (data.is_free_trial) {
        const hoursLeft = data.remaining_trial_hours !== undefined ? data.remaining_trial_hours : 24;
        const trialRem = data.trial_remaining_usd !== undefined ? '$' + Number(data.trial_remaining_usd).toFixed(2) : '$0.20';
        if (billingTrialText) billingTrialText.textContent = `Trial: ${trialRem} (${hoursLeft}h)`;
    } else {
        const balance = (data.wallet_balance_usd !== undefined) ? '$' + Number(data.wallet_balance_usd).toFixed(2) : '$0.00';
        if (billingTrialText) billingTrialText.textContent = `Wallet: ${balance}`;
    }

    // Step Pills in Left Banner Card
    const trialPillLabel = document.getElementById('modalTrialPillLabel');
    if (trialPillLabel) {
        if (data.is_free_trial) {
            const trialRem = data.trial_remaining_usd !== undefined ? '$' + Number(data.trial_remaining_usd).toFixed(2) : '$0.20';
            trialPillLabel.textContent = `24h Free Trial (${trialRem} of $0.20 · ${data.remaining_trial_hours || 24}h)`;
        } else if (data.remaining_trial_seconds > 0) {
            trialPillLabel.textContent = `Trial $0.20 Limit Reached`;
        } else {
            trialPillLabel.textContent = `Pay-As-You-Go Billing Active`;
        }
    }

    const balancePillLabel = document.getElementById('modalBalancePillLabel');
    if (balancePillLabel) {
        balancePillLabel.textContent = `Balance: $${Number(data.wallet_balance_usd || 0).toFixed(2)} USD`;
    }

    const tokenPillLabel = document.getElementById('modalTokenPillLabel');
    if (tokenPillLabel) {
        tokenPillLabel.textContent = `Tokens: ${formattedTokens} processed`;
    }

    const historyBox = document.getElementById('paymentHistoryList');
    if (historyBox) {
        const history = data.payment_history || [];
        if (history.length === 0) {
            historyBox.innerHTML = '<div class="history-empty">No previous top-up transactions.</div>';
        } else {
            historyBox.innerHTML = history.slice().reverse().map(item => `
                <div class="history-item-card">
                    <div>
                        <strong style="color: #10b981;">+$${Number(item.amount_usd).toFixed(2)} USD</strong>
                        <span class="history-gateway-badge">${escapeHtml(item.gateway || 'paystack')}</span>
                    </div>
                    <div style="font-size: 11px; color: #a1a1aa;">
                        ${new Date(item.timestamp * 1000).toLocaleDateString()} ${new Date(item.timestamp * 1000).toLocaleTimeString([], {hour: '2-digit', minute:'2-digit'})}
                    </div>
                </div>
            `).join('');
        }
    }
}

async function fetchBillingData() {
    try {
        const baseUrl = 'http://127.0.0.1:8932';
        const res = await fetch(`${baseUrl}/api/billing_status`, { cache: 'no-store' });
        const data = await res.json();
        updateWalletModalUI(data);
    } catch (e) {
        
    }
}

async function executePayment() {
    const btnPay = document.getElementById('btnPayNow');
    const btnText = document.getElementById('btnPayText');
    const emailInput = document.getElementById('topupEmail');
    const email = (emailInput && emailInput.value.trim()) ? emailInput.value.trim() : '';

    if (!email || !email.includes('@')) {
        if (window.showToast) window.showToast('Please enter a valid receipt email containing @', 'error');
        else alert('Please enter a valid receipt email containing @');
        return;
    }

    if (!selectedTopupAmount || selectedTopupAmount < 1) {
        if (window.showToast) window.showToast('Minimum top-up amount is $1.00 USD', 'error');
        else alert('Minimum top-up amount is $1.00 USD');
        return;
    }

    if (btnPay) btnPay.disabled = true;
    if (btnText) btnText.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> Initializing ${selectedGatewayName.toUpperCase()}...`;

    try {
        const baseUrl = 'http://127.0.0.1:8932';
        const res = await fetch(`${baseUrl}/api/payment/initialize`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                gateway: selectedGatewayName,
                amount_usd: selectedTopupAmount,
                email: email,
                currency: 'USD'
            })
        });

        const data = await res.json();
        if (data.status === 'success' && data.checkout_url) {
            if (window.showToast) window.showToast(`Opening ${selectedGatewayName.toUpperCase()} Secure Checkout...`, 'info');
            const payWindow = window.open(data.checkout_url, '_blank', 'width=600,height=700');

            const verifyRef = data.reference;
            window._pendingPaymentRef = {
                gateway: selectedGatewayName,
                reference: verifyRef,
                email: email
            };
            const manualVerifyBtn = document.getElementById('btnManualVerifyPay');
            if (manualVerifyBtn) manualVerifyBtn.style.display = 'flex';

            let pollAttempts = 0;
            const pollInterval = setInterval(async () => {
                pollAttempts++;
                if (pollAttempts > 60) {
                    clearInterval(pollInterval);
                    if (btnPay) btnPay.disabled = false;
                    updatePayButtonText();
                    if (window.showToast) window.showToast('Checkout awaiting confirmation. Click "Verify Last Payment" after paying.', 'info');
                    return;
                }
                try {
                    const vRes = await fetch(`${baseUrl}/api/payment/verify`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            gateway: selectedGatewayName,
                            reference: verifyRef,
                            email: email
                        })
                    });
                    const vData = await vRes.json();
                    if (vData.status === 'success' && vData.billing) {
                        clearInterval(pollInterval);
                        window._pendingPaymentRef = null;
                        if (manualVerifyBtn) manualVerifyBtn.style.display = 'none';
                        try { if (payWindow && !payWindow.closed) payWindow.close(); } catch (_) {}
                        updateWalletModalUI(vData.billing);
                        if (window.showToast) window.showToast(`Success! Balance updated.`, 'success');
                        else alert(`Success! Balance updated.`);
                        if (btnPay) btnPay.disabled = false;
                        updatePayButtonText();
                    }
                } catch (err) {}
            }, 3000);
        } else {
            if (window.showToast) window.showToast(data.message || 'Payment initialization failed', 'error');
            else alert(data.message || 'Payment initialization failed');
            if (btnPay) btnPay.disabled = false;
            updatePayButtonText();
        }
    } catch (err) {
        if (window.showToast) window.showToast('Failed to connect to payment server: ' + err.message, 'error');
        else alert('Failed to connect to payment server: ' + err.message);
        if (btnPay) btnPay.disabled = false;
        updatePayButtonText();
    }
}

window.manualVerifyPayment = async function() {
    const pending = window._pendingPaymentRef;
    const btn = document.getElementById('btnManualVerifyPay');
    if (!pending) {
        await fetchBillingData();
        if (window.showToast) window.showToast('Refreshed wallet balance from server.', 'info');
        return;
    }
    if (btn) btn.disabled = true;
    try {
        const vRes = await fetch('http://127.0.0.1:8932/api/payment/verify', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(pending)
        });
        const vData = await vRes.json();
        if (vData.status === 'success' && vData.billing) {
            window._pendingPaymentRef = null;
            if (btn) btn.style.display = 'none';
            updateWalletModalUI(vData.billing);
            if (window.showToast) window.showToast('Payment verified! Balance updated.', 'success');
        } else {
            if (window.showToast) window.showToast(vData.message || 'Payment not confirmed yet. Retry in a moment.', 'info');
        }
    } catch (err) {
        if (window.showToast) window.showToast('Verification failed: ' + err.message, 'error');
    } finally {
        if (btn) btn.disabled = false;
    }
};

function updateDesktopBillingStatus() {
    if (document.hidden) return;
    fetchBillingData();
}
// Live billing updates arrive over Socket.IO token_usage_update; keep a low-frequency 60s safety sync
setInterval(updateDesktopBillingStatus, 60000);
updateDesktopBillingStatus();

document.addEventListener('DOMContentLoaded', () => {
    const fileInput = document.getElementById('chat-attachment-input');
    const previewContainer = document.getElementById('attachment-preview-container');

    if (fileInput) {
        fileInput.addEventListener('change', (e) => {
            for (let i = 0; i < e.target.files.length; i++) {
                selectedFiles.push(e.target.files[i]);
            }
            renderPreviews();
            fileInput.value = '';
        });
    }

    // Support pasting images & files directly from clipboard (Ctrl+V / Cmd+V / Paste)
    document.addEventListener('paste', (e) => {
        const clipboardData = e.clipboardData || (e.originalEvent && e.originalEvent.clipboardData) || window.clipboardData;
        if (!clipboardData) return;

        const items = clipboardData.items;
        const files = clipboardData.files;
        let hasPastedFiles = false;

        if (items) {
            for (let i = 0; i < items.length; i++) {
                const item = items[i];
                if (item.kind === 'file') {
                    const file = item.getAsFile();
                    if (file) {
                        let name = file.name;
                        if (!name || name === 'image.png') {
                            const ext = file.type.split('/')[1] || 'png';
                            name = `pasted_image_${Date.now()}_${i}.${ext}`;
                        }
                        const renamedFile = new File([file], name, { type: file.type });
                        selectedFiles.push(renamedFile);
                        hasPastedFiles = true;
                    }
                }
            }
        } else if (files && files.length > 0) {
            for (let i = 0; i < files.length; i++) {
                selectedFiles.push(files[i]);
                hasPastedFiles = true;
            }
        }

        if (hasPastedFiles) {
            e.preventDefault();
            renderPreviews();
            if (typeof showToast === 'function') {
                showToast('Image pasted into chat!', 'info');
            }
        }
    });
    
    window.toggleAttachmentMenu = function() {
        const menu = document.getElementById('attachment-menu');
        if (menu.style.display === 'none') {
            menu.style.display = 'block';
        } else {
            menu.style.display = 'none';
        }
    };
    
    window.triggerUpload = function(acceptType) {
        const fileInput = document.getElementById('chat-attachment-input');
        fileInput.accept = acceptType;
        fileInput.click();
        document.getElementById('attachment-menu').style.display = 'none';
    };
    
    // Hide menu if clicked outside
    document.addEventListener('click', function(event) {
        const menu = document.getElementById('attachment-menu');
        const btn = document.querySelector('button[onclick="toggleAttachmentMenu()"]');
        if (menu && btn && !menu.contains(event.target) && !btn.contains(event.target)) {
            menu.style.display = 'none';
        }
    });

    function renderPreviews() {
        if (!previewContainer) return;
        revokeBlobList(_activePreviewBlobUrls);
        previewContainer.innerHTML = '';
        selectedFiles.forEach((file, index) => {
            const item = document.createElement('div');
            item.className = 'attachment-preview-item';
            
            if (file.type.startsWith('image/')) {
                const img = document.createElement('img');
                const blobUrl = URL.createObjectURL(file);
                _activePreviewBlobUrls.push(blobUrl);
                img.src = blobUrl;
                item.appendChild(img);
            } else {
                const icon = document.createElement('i');
                icon.className = 'fa-solid fa-file-lines doc-icon';
                item.appendChild(icon);
            }
            
            const removeBtn = document.createElement('button');
            removeBtn.className = 'remove-btn';
            removeBtn.innerHTML = '<i class="fa-solid fa-xmark"></i>';
            removeBtn.onclick = () => {
                selectedFiles.splice(index, 1);
                renderPreviews();
            };
            item.appendChild(removeBtn);
            previewContainer.appendChild(item);
        });
    }

    const inputField = document.getElementById('user-input');
    const sendBtn = document.getElementById('send-btn');
    const micBtn = document.getElementById('mic-btn');
    
    const initialView = document.getElementById('initial-view');
    const chatHistory = document.getElementById('chat-history');
    const orbContainer = document.querySelector('.orb-container');
    
    let isFirstMessage = true;
    let isRecording = false;

    // Transition UI from Landing to Chat mode
    function transitionToChat() {
        if (!isFirstMessage) return;
        isFirstMessage = false;

        // Fade out initial text
        initialView.classList.add('fade-out');
        
        setTimeout(() => {
            initialView.style.display = 'none';
            // Show chat history
            chatHistory.classList.remove('hidden');
            // Move orb
            orbContainer.classList.add('docked');
            document.body.appendChild(orbContainer); // Move out of initial view to body for absolute positioning
        }, 500);
    }

    function sendDesktopNotification(text) {
        if (!text) return;
        if (document.hasFocus()) return; // Don't show notification if the user is already looking at the app
        
        const sanitizedText = String(text).replace(/—/g, '-').replace(/–/g, '-');
        const cleanText = sanitizedText.replace(/[*_~`]/g, '').slice(0, 150) + (sanitizedText.length > 150 ? '...' : '');
        if (window.electronAPI && window.electronAPI.showNotification) {
            window.electronAPI.showNotification(cleanText);
        }
    }

    function addMessage(sender, text, attachmentsHtml = null, workedFor = null, rawPromptOverride = null, serverIndex = null) {
        const msgDiv = document.createElement('div');
        msgDiv.className = `message ${sender.toLowerCase()}`;
        const domMsgIndex = (serverIndex !== null && serverIndex !== undefined)
            ? serverIndex
            : chatHistory.querySelectorAll('.message').length;
        msgDiv.dataset.msgIndex = String(domMsgIndex);
        
        if (attachmentsHtml) {
            const attContainer = document.createElement('div');
            attContainer.innerHTML = sanitizeRenderedHtml(attachmentsHtml);
            if (attContainer.firstChild) msgDiv.appendChild(attContainer.firstChild); 
        }

        if (text && text.trim() !== '') {
            const contentDiv = document.createElement('div');
            contentDiv.className = 'msg-content';
            contentDiv.style.position = 'relative';
            
            const textDiv = document.createElement('div');
            textDiv.style.paddingRight = sender.toLowerCase() === 'user' ? '56px' : '24px';
            if (sender.toLowerCase() === 'user') {
                textDiv.innerHTML = escapeHtml(rawPromptOverride !== null ? rawPromptOverride : text).replace(/\n/g, '<br>');
            } else {
                textDiv.innerHTML = sanitizeRenderedHtml(text);
            }
            contentDiv.appendChild(textDiv);

            if (workedFor && sender.toLowerCase() === 'ai') {
                const workedDiv = document.createElement('div');
                workedDiv.className = 'worked-for-container';
                workedDiv.innerHTML = `<span class="worked-for-badge"><i class="fa-solid fa-clock"></i> Worked for ${escapeHtml(workedFor)}</span>`;
                contentDiv.appendChild(workedDiv);
            }
            
            if (sender.toLowerCase() === 'user') {
                msgDiv.dataset.rawPrompt = rawPromptOverride !== null ? rawPromptOverride : text;
                const editBtn = document.createElement('button');
                editBtn.className = 'msg-edit-btn-icon';
                editBtn.title = 'Edit prompt';
                editBtn.innerHTML = '<i class="fa-solid fa-pen"></i>';
                editBtn.onclick = (e) => {
                    e.stopPropagation();
                    openPromptEditor(msgDiv);
                };
                contentDiv.appendChild(editBtn);
            }

            const copyBtn = document.createElement('button');
            copyBtn.className = 'msg-copy-btn';
            copyBtn.innerHTML = '<i class="fa-regular fa-copy"></i>';
            copyBtn.onclick = () => {
                navigator.clipboard.writeText(textDiv.innerText);
                copyBtn.innerHTML = '<i class="fa-solid fa-check"></i>';
                setTimeout(() => copyBtn.innerHTML = '<i class="fa-regular fa-copy"></i>', 2000);
            };
            contentDiv.appendChild(copyBtn);
            
            msgDiv.appendChild(contentDiv);

            if (sender.toLowerCase() === 'user') {
                const editBox = document.createElement('div');
                editBox.className = 'msg-edit-box';
                editBox.style.display = 'none';
                editBox.innerHTML = `
                    <textarea class="msg-edit-textarea" rows="2"></textarea>
                    <div class="msg-edit-actions">
                        <button class="msg-edit-btn cancel">Cancel</button>
                        <button class="msg-edit-btn submit">Update</button>
                    </div>
                `;
                
                const textarea = editBox.querySelector('.msg-edit-textarea');
                const cancelBtn = editBox.querySelector('.msg-edit-btn.cancel');
                const submitBtn = editBox.querySelector('.msg-edit-btn.submit');
                
                cancelBtn.onclick = () => {
                    editBox.style.display = 'none';
                    contentDiv.style.display = '';
                };
                
                textarea.addEventListener('input', () => {
                    textarea.style.height = 'auto';
                    textarea.style.height = Math.min(textarea.scrollHeight, 200) + 'px';
                });
                
                textarea.addEventListener('keydown', (ev) => {
                    if (ev.key === 'Enter' && !ev.shiftKey) {
                        ev.preventDefault();
                        submitBtn.click();
                    } else if (ev.key === 'Escape') {
                        cancelBtn.click();
                    }
                });
                
                submitBtn.onclick = () => {
                    const newPrompt = textarea.value.trim();
                    if (!newPrompt) return;
                    triggerPromptEdit(msgDiv, newPrompt);
                };
                
                msgDiv.appendChild(editBox);
            }
        }

        chatHistory.appendChild(msgDiv);
        smartScrollToBottom(true);
    }

    function openPromptEditor(msgDiv) {
        if (isSubmitting || isProcessingText) return;
        const contentDiv = msgDiv.querySelector('.msg-content');
        const editBox = msgDiv.querySelector('.msg-edit-box');
        if (!contentDiv || !editBox) return;
        const textarea = editBox.querySelector('.msg-edit-textarea');

        document.querySelectorAll('.msg-edit-box').forEach(box => {
            if (box !== editBox && box.style.display !== 'none') {
                box.style.display = 'none';
                const parentContent = box.parentElement.querySelector('.msg-content');
                if (parentContent) parentContent.style.display = '';
            }
        });

        textarea.value = msgDiv.dataset.rawPrompt || '';
        contentDiv.style.display = 'none';
        editBox.style.display = 'flex';
        textarea.style.height = 'auto';
        textarea.style.height = Math.min(textarea.scrollHeight + 5, 200) + 'px';
        textarea.focus();
    }

    async function triggerPromptEdit(msgDiv, newPrompt) {
        if (isSubmitting || isProcessingText) return;
        const allMsgs = Array.from(chatHistory.querySelectorAll('.message'));
        const parsedIdx = parseInt(msgDiv.dataset.msgIndex || '', 10);
        const editIndex = Number.isInteger(parsedIdx) && parsedIdx >= 0 ? parsedIdx : allMsgs.indexOf(msgDiv);
        if (editIndex === -1) return;

        let current = msgDiv;
        while (current) {
            const next = current.nextElementSibling;
            current.remove();
            current = next;
        }

        await sendText(false, newPrompt, editIndex);
    }

    window.scrollToBottom = function(e) {
        if (e && e.currentTarget) {
            try { e.currentTarget.blur(); } catch(err) {}
        }
        if (document.activeElement) {
            try { document.activeElement.blur(); } catch(err) {}
        }
        if (chatHistory) {
            chatHistory.scrollTo({ top: chatHistory.scrollHeight, behavior: 'smooth' });
        }
    };

    function smartScrollToBottom(force = false) {
        if (!chatHistory) return;
        if (force) {
            chatHistory.scrollTop = chatHistory.scrollHeight;
            return;
        }
        const distanceFromBottom = chatHistory.scrollHeight - chatHistory.scrollTop - chatHistory.clientHeight;
        if (distanceFromBottom < 150) {
            chatHistory.scrollTop = chatHistory.scrollHeight;
        }
    }


    if (chatHistory) {
        chatHistory.addEventListener('scroll', () => {
            const scrollBtn = document.getElementById('scrollToBottomBtn');
            if (!scrollBtn) return;
            const distanceFromBottom = chatHistory.scrollHeight - chatHistory.scrollTop - chatHistory.clientHeight;
            if (distanceFromBottom > 100) {
                scrollBtn.classList.remove('hidden');
            } else {
                scrollBtn.classList.add('hidden');
            }
        });
    }

    if (typeof marked !== 'undefined' && marked.setOptions) {
        try {
            marked.setOptions({ breaks: true, gfm: true });
        } catch(e) {}
    }

    function formatMarkdownAndProxyImages(text) {
        if (!text) return '';
        // Sanitize em dashes, en dashes, horizontal bars, and html entities globally
        let sanitized = String(text).trim().replace(/[—–―⸺⸻]/g, '-').replace(/&(?:mdash|ndash|#8212|#8211|#x2014|#x2013);/gi, '-');
        let parsed = typeof marked !== 'undefined' ? marked.parse(sanitized) : escapeHtml(sanitized).replace(/\n/g, '<br>');
        parsed = sanitizeRenderedHtml(String(parsed).trim().replace(/(<p>\s*(<br\s*\/?>)?\s*<\/p>|<br\s*\/?>|\s)+$/gi, '').trim());
        const hostPrefix = 'http://127.0.0.1:8932';
        return parsed.replace(/src=["'](file:\/\/[^"']+|\/[^"']+|[A-Za-z]:\\[^"']+|[^\s"']+\.(?:png|jpg|jpeg|webp|gif|svg))["']/gi, (match, p1) => {
            if (p1.startsWith('http://') || p1.startsWith('https://') || p1.startsWith('data:')) {
                return match;
            }
            const cleanPath = p1.replace(/^file:\/\//, '');
            const proxyUrl = `${hostPrefix}/api/file?path=${encodeURIComponent(cleanPath)}`;
            return `src="${proxyUrl}" class="ai-generated-img"`;
        });
    }

    // Wraps consecutive .ai-generated-img elements in a flex container
    function wrapGeneratedImages(parentEl) {
        if (!parentEl) return;
        const imgs = parentEl.querySelectorAll('img.ai-generated-img');
        if (imgs.length === 0) return;

        // Group consecutive images (they may be inside <p> tags from markdown)
        const groups = [];
        let currentGroup = [];

        imgs.forEach(img => {
            // Get the top-level wrapper (the <p> or the img itself if not wrapped)
            const wrapper = img.closest('p') || img;
            if (currentGroup.length === 0) {
                currentGroup.push({ wrapper, img });
            } else {
                const lastWrapper = currentGroup[currentGroup.length - 1].wrapper;
                // Check if this wrapper is the next sibling (possibly with whitespace text nodes)
                let next = lastWrapper.nextSibling;
                while (next && next.nodeType === 3 && next.textContent.trim() === '') {
                    next = next.nextSibling;
                }
                if (next === wrapper) {
                    currentGroup.push({ wrapper, img });
                } else {
                    groups.push([...currentGroup]);
                    currentGroup = [{ wrapper, img }];
                }
            }
        });
        if (currentGroup.length > 0) groups.push(currentGroup);

        groups.forEach(group => {
            const container = document.createElement('div');
            container.className = 'ai-generated-container';
            const firstWrapper = group[0].wrapper;
            firstWrapper.parentNode.insertBefore(container, firstWrapper);
            group.forEach(({ wrapper, img }) => {
                // Pull the img out of its <p> wrapper if needed
                container.appendChild(img);
                if (wrapper !== img && wrapper.children.length === 0 && wrapper.textContent.trim() === '') {
                    wrapper.remove();
                }
            });
        });
    }

    function createAiMessage(loadingId) {
        const msgDiv = document.createElement('div');
        msgDiv.className = 'message ai';
        msgDiv.id = `msg-${loadingId}`;
        
        const contentDiv = document.createElement('div');
        contentDiv.className = 'msg-content';
        contentDiv.style.position = 'relative';
        
        const innerContainer = document.createElement('div');
        innerContainer.style.paddingRight = '24px';
        innerContainer.innerHTML = `<div id="events-container-${loadingId}" class="events-container"><div class="ai-event" id="event-${loadingId}-init"><div class="ai-loading-indicator"><div class="typing-indicator"><span></span><span></span><span></span></div></div></div></div><div id="text-response-${loadingId}"></div><div id="worked-for-${loadingId}" class="worked-for-container" style="display: none;"></div>`;
        contentDiv.appendChild(innerContainer);

        const copyBtn = document.createElement('button');
        copyBtn.className = 'msg-copy-btn';
        copyBtn.innerHTML = '<i class="fa-regular fa-copy"></i>';
        copyBtn.onclick = () => {
            const textResponse = document.getElementById(`text-response-${loadingId}`);
            if (textResponse) {
                navigator.clipboard.writeText(textResponse.innerText);
                copyBtn.innerHTML = '<i class="fa-solid fa-check"></i>';
                setTimeout(() => copyBtn.innerHTML = '<i class="fa-regular fa-copy"></i>', 2000);
            }
        };
        contentDiv.appendChild(copyBtn);
        
        msgDiv.appendChild(contentDiv);
        chatHistory.appendChild(msgDiv);
        smartScrollToBottom(true);

        let pendingStreamText = null;
        let streamRenderTimer = null;
        const cancelPendingStreamRender = () => {
            if (streamRenderTimer) {
                clearTimeout(streamRenderTimer);
                streamRenderTimer = null;
            }
            pendingStreamText = null;
        };

        return {
            setStreamingText: function(partialText) {
                pendingStreamText = partialText;
                if (streamRenderTimer) return;
                streamRenderTimer = setTimeout(() => {
                    streamRenderTimer = null;
                    if (pendingStreamText === null) return;
                    const textToRender = pendingStreamText;
                    const initEl = document.getElementById(`event-${loadingId}-init`);
                    if (initEl) initEl.remove();
                    const textResponse = document.getElementById(`text-response-${loadingId}`);
                    if (textResponse) {
                        textResponse.innerHTML = formatMarkdownAndProxyImages(textToRender);
                    }
                    smartScrollToBottom(false);
                }, 50);
            },
            updateEvents: function(events) {
                const container = document.getElementById(`events-container-${loadingId}`);
                if (!container || !events || events.length === 0) return;
                
                const initEl = document.getElementById(`event-${loadingId}-init`);
                if (initEl) initEl.remove();
                
                container.style.display = '';
                let didUpdate = false;
                events.forEach(ev => {
                    let el = document.getElementById(`event-${loadingId}-${ev.id}`);
                    if (!el) {
                        el = document.createElement('div');
                        el.id = `event-${loadingId}-${ev.id}`;
                        el.className = 'ai-event';
                        container.appendChild(el);
                        didUpdate = true;
                    }
                    
                    const existingDetails = el.querySelector('details');
                    const isOpen = existingDetails ? existingDetails.open : false;

                    const isThink = ev.type === "think";
                    const eventClass = isThink ? "ai-steps-details thought-event" : "ai-steps-details command-event";

                    if (ev.status === "running") {
                        const rawContentStr = String(ev.content || '');
                        const kidsCount = Array.isArray(ev.children) ? ev.children.length : 0;
                        const contentStr = rawContentStr + (kidsCount ? `|k${kidsCount}` : '');
                        if (el.dataset.status !== "running" || el.dataset.contentHash !== contentStr) {
                            el.dataset.status = "running";
                            el.dataset.contentHash = contentStr;
                            const isSubagent = !isThink && /delegate_codebase_scan|review_and_verify/.test(rawContentStr);
                            if (isSubagent) el.dataset.subagent = "true";
                            let label = isThink ? "Thinking..." : (isSubagent ? "Subagent exploring the codebase..." : "Running a command...");
                            if (rawContentStr || kidsCount) {
                                let rawRun = rawContentStr;
                                if (isThink && /\b(?:rule|rules|instruction|prompt|guardrail|policy|cannot\s+reveal|not\s+reveal|share\s+information)\b/i.test(rawRun)) {
                                    rawRun = "Analyzing request and planning execution...";
                                }
                                let content = formatMarkdownAndProxyImages(rawRun);
                                const shouldOpenRunning = isThink || isOpen;
                                const stepHtml = content ? `<div class="ai-step"><i class="fa-solid fa-code-commit" style="margin-top: 4px;"></i> <div class="ai-step-content">${content}</div></div>` : '';
                                el.innerHTML = `<details class="${eventClass}"${shouldOpenRunning ? ' open' : ''}><summary class="ai-steps-summary"><i class="fa-solid fa-circle-notch fa-spin" style="color: #8b5cf6;"></i> ${label}</summary>${stepHtml}</details>`;
                            } else {
                                el.innerHTML = `<span class="event-running"><i class="fa-solid fa-circle-notch fa-spin"></i> ${label}</span>`;
                            }
                            didUpdate = true;
                        }
                    } else if (ev.status === "completed") {
                        const contentStr = String(ev.content || '');
                        if (el.dataset.completed !== "true" || el.dataset.contentHash !== contentStr) {
                            el.dataset.completed = "true";
                            el.dataset.contentHash = contentStr;
                            let durStr = ev.duration ? ` for ${ev.duration}` : "";
                            const isSubagent = !isThink && /delegate_codebase_scan|review_and_verify/.test(contentStr);
                            if (isSubagent) el.dataset.subagent = "true";
                            let label = isThink ? `Thought${durStr}` : (isSubagent ? `Subagent explored the codebase${durStr}` : `Ran a command${durStr}`);
                            let defaultFallback = isThink ? "Analyzed query and planned execution." : "Command completed successfully.";
                            let rawContent = ev.content || "";
                            if (isThink && /\b(?:rule|rules|instruction|prompt|guardrail|policy|cannot\s+reveal|not\s+reveal|share\s+information)\b/i.test(rawContent)) {
                                rawContent = defaultFallback;
                            }
                            let content = rawContent ? formatMarkdownAndProxyImages(rawContent) : defaultFallback;
                            // ONLY thought blocks auto show / open on PC! Command blocks remain collapsed by default unless toggled open.
                            const shouldStayOpen = isThink ? true : isOpen;
                            el.innerHTML = `<details class="${eventClass}"${shouldStayOpen ? ' open' : ''}><summary class="ai-steps-summary"><i class="fa-solid fa-chevron-right arrow-icon"></i> ${label}</summary><div class="ai-step"><i class="fa-solid ${isSubagent ? 'fa-magnifying-glass' : 'fa-code-commit'}" style="margin-top: 4px;"></i> <div class="ai-step-content">${content}</div></div></details>`;
                            didUpdate = true;
                        }
                    }

                    // Nested subagent activity log (rides on ev.children, survives completion re-render)
                    if (Array.isArray(ev.children) && ev.children.length) {
                        let sub = el.querySelector('.ev-sublog');
                        const lastKid = ev.children[ev.children.length - 1] || {};
                        const subStamp = `${ev.children.length}|${String(lastKid.content || '')}`;
                        if (!sub || el.dataset.subStamp !== subStamp) {
                            el.dataset.subStamp = subStamp;
                            if (!sub) {
                                sub = document.createElement('div'); sub.className = 'ev-sublog';
                                const dHost = el.querySelector('details');
                                if (dHost) dHost.appendChild(sub); else el.appendChild(sub);
                            }
                            const _esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, m => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[m]));
                            sub.innerHTML = ev.children.map(c => `<div class="ev-subline"><i class="fa-solid fa-angle-right"></i><span>${_esc(c.content)}</span></div>`).join('');
                            const sumEl = el.querySelector('details > summary');
                            if (sumEl) {
                                let cnt = sumEl.querySelector('.ev-subcount');
                                if (!cnt) { cnt = document.createElement('span'); cnt.className = 'ev-subcount'; sumEl.appendChild(cnt); }
                                cnt.textContent = ` ${ev.children.length} ${ev.children.length === 1 ? 'step' : 'steps'}`;
                            }
                            didUpdate = true;
                        }
                    }

                });
                if (didUpdate) {
                    smartScrollToBottom(false);
                }
            },
            setReply: function(text, workedFor) {
                cancelPendingStreamRender();
                const container = document.getElementById(`events-container-${loadingId}`);
                if (container) {
                    // Hide intermediate thinking and command steps once final response is given
                    if (text && text.trim()) {
                        // Keep only the subagent exploration step so the codebase scan stays inspectable
                        const keep = Array.from(container.children).filter(c => c.dataset && c.dataset.subagent === "true");
                        if (keep.length) {
                            Array.from(container.children).forEach(c => { if (!keep.includes(c)) c.remove(); });
                            keep.forEach(c => {
                                c.style.display = '';
                                const stepCount = c.querySelectorAll('.ev-subline').length;
                                c.querySelectorAll('details').forEach(d => {
                                    const sum = d.querySelector('summary');
                                    if (sum && sum.querySelector('.fa-circle-notch')) {
                                        const baseTxt = (sum.textContent || '').replace(/\s*\d+\s*steps?\s*$/i, '').replace(/\.\.\.\s*$/, '').trim() || 'Subagent explored the codebase';
                                        sum.innerHTML = `<i class="fa-solid fa-chevron-right arrow-icon"></i> ${baseTxt}${stepCount ? ` · ${stepCount} step${stepCount > 1 ? 's' : ''}` : ''}`;
                                    }
                                    d.open = false;
                                });
                                c.dataset.finalized = "true";
                            });
                            container.style.display = '';
                        } else {
                            container.innerHTML = '';
                            container.style.display = 'none';
                        }
                    } else {
                        const runningEls = container.querySelectorAll('.event-running');
                        runningEls.forEach(el => {
                            const parent = el.closest('.ai-event');
                            if (parent && parent.dataset.completed !== "true") {
                                parent.remove();
                            }
                        });
                        if (container.children.length === 0) {
                            container.style.display = 'none';
                        }
                    }
                }
                const textResponse = document.getElementById(`text-response-${loadingId}`);
                if (textResponse) {
                    textResponse.innerHTML = formatMarkdownAndProxyImages(text);
                    wrapGeneratedImages(textResponse);
                }
                const workedContainer = document.getElementById(`worked-for-${loadingId}`);
                if (workedContainer && workedFor) {
                    workedContainer.innerHTML = `<span class="worked-for-badge"><i class="fa-solid fa-clock"></i> Worked for ${workedFor}</span>`;
                    workedContainer.style.display = 'block';
                }
                smartScrollToBottom(false);
            },
            setError: function(text) {
                cancelPendingStreamRender();
                const container = document.getElementById(`events-container-${loadingId}`);
                if (container) {
                    container.innerHTML = '';
                    container.style.display = 'none';
                }
                const textResponse = document.getElementById(`text-response-${loadingId}`);
                if (textResponse) {
                    textResponse.innerHTML = formatMarkdownAndProxyImages(text);
                    wrapGeneratedImages(textResponse);
                }
                smartScrollToBottom(false);
            }
        };
    }

    let isProcessingText = false;
    let isSubmitting = false;
    let currentAbortController = null;
    let currentAiMessage = null;
    let statusInterval = null;

    async function stopGeneration() {
        if (!isProcessingText) return;

        
        // Abort the fetch request
        if (currentAbortController) {
            currentAbortController.abort();
            currentAbortController = null;
        }
        
        // Show Stopped by user on active message
        if (currentAiMessage) {
            currentAiMessage.setError("Stopped by user.");
            currentAiMessage = null;
        }
        
        // Tell the backend to stop
        try {
            await fetch('http://127.0.0.1:8932/api/stop', { method: 'POST' });
        } catch(e) {}
        if (typeof window.renderPlanDialogue === 'function') {
            window.renderPlanDialogue([]);
        }
        
        // Reset UI
        isSubmitting = false;
        isProcessingText = false;
        inputField.disabled = false;
        
        const sendIcon = document.getElementById('send-icon');
        if (sendIcon) {
            sendIcon.className = 'fa-solid fa-arrow-up';
            sendIcon.style.color = '';
        }
        
        if (statusInterval) {
            clearInterval(statusInterval);
            statusInterval = null;
        }
        
        inputField.focus();
    }

    async function sendText(isVoice = false, overrideText = null, editIndex = null) {
        if (!window.currentUser) {
            showAuthOverlay();
            if (typeof showToast === 'function') {
                showToast("Authentication required: Please log in to your account to send messages.", "error");
            }
            if (inputField) {
                inputField.disabled = true;
                inputField.placeholder = "Authentication required: Please sign in...";
            }
            return;
        }
        if (isSubmitting || isProcessingText) return;
        const text = overrideText !== null ? overrideText.trim() : inputField.value.trim();
        if (!text && selectedFiles.length === 0) return;

        // Synchronously lock and clear input immediately before any async awaits
        if (text && typeof window.recordPromptHistory === 'function') {
            window.recordPromptHistory(text);
        }
        isSubmitting = true;
        isProcessingText = true;
        if (overrideText === null) {
            inputField.value = '';
            inputField.style.height = 'auto';
        }
        if (typeof window.clearGhostSuggestion === 'function') {
            window.clearGhostSuggestion();
        }
        inputField.disabled = true;

        const sendIcon = document.getElementById('send-icon');
        if (sendIcon) {
            sendIcon.className = 'fa-solid fa-stop';
            sendIcon.style.color = '#ef4444'; // Red color for stop
        }

        // Auto-kill previous audio (fire-and-forget)
        try {
            fetch('http://127.0.0.1:8932/api/kill_audio', { method: 'POST' }).catch(() => {});
        } catch(e) {}

        transitionToChat();
        
        let attachmentHtml = '';
        selectedFiles.forEach(file => {
            if (file.type.startsWith('image/')) {
                const chatBlobUrl = URL.createObjectURL(file);
                _activeChatBlobUrls.push(chatBlobUrl);
                attachmentHtml += `<img src="${chatBlobUrl}" class="chat-attachment-img">`;
            } else {
                attachmentHtml += `<div style="background: rgba(255,255,255,0.1); padding: 8px; border-radius: 6px; margin-top: 10px; font-size: 12px;"><i class="fa-solid fa-file-lines"></i> ${escapeHtml(file.name)}</div>`;
            }
        });
        
        const attHtmlFinal = attachmentHtml ? `<div class="chat-attachment-container">${attachmentHtml}</div>` : null;
        addMessage('User', text, attHtmlFinal);
        
        const loadingId = Date.now();
        const aiMessage = createAiMessage(loadingId);
        currentAiMessage = aiMessage;
        window._activeDesktopAiMessage = aiMessage;

        // Real-time agent events arrive over Socket.IO; only poll HTTP status as a fallback when socket is disconnected
        let pollStatus = true;
        statusInterval = setInterval(async () => {
            if (!pollStatus) {
                if (statusInterval) clearInterval(statusInterval);
                return;
            }
            if (window.socket && window.socket.connected) {
                return;
            }
            try {
                const res = await fetch('http://127.0.0.1:8932/api/status');
                const data = await res.json();
                if (data.events) {
                    aiMessage.updateEvents(data.events);
                }
                if (Array.isArray(data.plan) && typeof window.renderPlanDialogue === 'function') {
                    window.renderPlanDialogue(data.plan, currentSessionId);
                }
            } catch (e) {
                // ignore
            }
        }, 1200);

        try {
            currentAbortController = new AbortController();
            const formData = new FormData();
            formData.append('text', text);
            if (currentSessionId) {
                formData.append('session_id', currentSessionId);
            }
            if (editIndex !== null && editIndex !== undefined) {
                formData.append('edit_index', editIndex);
            }
            if (isVoice) {
                formData.append('is_voice', 'true');
            }
            selectedFiles.forEach(file => {
                formData.append('attachments', file);
            });
            
            // clear attachments after sending
            revokeBlobList(_activePreviewBlobUrls);
            selectedFiles = [];
            if (document.getElementById('attachment-preview-container')) {
                document.getElementById('attachment-preview-container').innerHTML = '';
            }

            const response = await fetch('http://127.0.0.1:8932/api/chat', {
                method: 'POST',
                body: formData,
                signal: currentAbortController.signal
            });
            const data = await response.json();
            
            if (data.session_id) {
                currentSessionId = data.session_id;
                fetchDesktopHistory();
            }

            if (data.billing) {
                updateWalletModalUI(data.billing);
            }

            if (data.events) {
                aiMessage.updateEvents(data.events);
            }
            if (Array.isArray(data.plan) && typeof window.renderPlanDialogue === 'function') {
                window.renderPlanDialogue(data.plan, data.session_id || currentSessionId);
            }
            if (data.reply) {
                aiMessage.setReply(data.reply, data.worked_for);
                sendDesktopNotification(data.reply);
            } else {
                aiMessage.setError(data.error || "Unknown Error");
            }
            
        } catch (e) {
            if (e.name === 'AbortError') {
                aiMessage.setError("Stopped by user.");
            } else {
                let recovered = false;
                try {
                    let pollMisses = 0;
                    for (let w = 0; w < 240; w++) {
                        if (currentAbortController && currentAbortController.signal.aborted) break;
                        try {
                            const stRes = await fetch('http://127.0.0.1:8932/api/status', { cache: 'no-store' });
                            if (!stRes.ok) throw new Error(`HTTP ${stRes.status}`);
                            pollMisses = 0;
                            const st = await stRes.json();
                            if (st.events) aiMessage.updateEvents(st.events);
                            if (Array.isArray(st.plan) && typeof window.renderPlanDialogue === 'function') {
                                window.renderPlanDialogue(st.plan, st.session_id || currentSessionId);
                            }
                            if (!st.is_processing) {
                                const targetSid = st.session_id || currentSessionId;
                                if (targetSid) {
                                    const hRes = await fetch(`http://127.0.0.1:8932/api/history/${encodeURIComponent(targetSid)}`, { cache: 'no-store' });
                                    if (hRes.ok) {
                                        const sess = await hRes.json();
                                        const msgs = Array.isArray(sess.messages) ? sess.messages : [];
                                        const lastMsg = msgs.length ? msgs[msgs.length - 1] : null;
                                        if (lastMsg && lastMsg.sender === 'AI') {
                                            currentSessionId = targetSid;
                                            if (lastMsg.events) aiMessage.updateEvents(lastMsg.events);
                                            aiMessage.setReply(lastMsg.text || '', lastMsg.worked_for || null);
                                            fetchDesktopHistory();
                                            updateDesktopBillingStatus();
                                            recovered = true;
                                            break;
                                        }
                                    }
                                }
                                break;
                            }
                        } catch (_) {
                            pollMisses += 1;
                            if (pollMisses >= 3) break;
                        }
                        await new Promise(r => setTimeout(r, 1500));
                    }
                } catch (_) {}
                if (!recovered) {
                    aiMessage.setError("Error connecting to backend.");
                }
            }
        } finally {
            pollStatus = false;
            window._activeDesktopAiMessage = null;
            if (statusInterval) {
                clearInterval(statusInterval);
                statusInterval = null;
            }
            
            isSubmitting = false;
            isProcessingText = false;
            if (window.currentUser) {
                inputField.disabled = false;
                inputField.placeholder = "Ask Anything...";
                inputField.focus();
            } else {
                inputField.disabled = true;
                inputField.placeholder = "Authentication required: Please sign in...";
            }
            
            const sendIcon = document.getElementById('send-icon');
            if (sendIcon) {
                sendIcon.className = 'fa-solid fa-arrow-up';
                sendIcon.style.color = '';
            }
        }
    }

    let audioContext = null;
    let audioStream = null;
    let animationId = null;
    let mediaRecorder = null;
    let audioChunks = [];

    async function startVoice() {
        if (isRecording) {
            if (mediaRecorder && mediaRecorder.state !== "inactive") {
                mediaRecorder.stop();
            }
            return;
        }
        
        // Auto-kill previous audio and AI task
        try {
            await fetch('http://127.0.0.1:8932/api/kill_audio', { method: 'POST' });
            if (isProcessingText) {
                await stopGeneration();
            }
        } catch(e) {}
        
        isRecording = true;
        micBtn.classList.add('recording');
        micBtn.innerHTML = '<i class="fa-solid fa-stop"></i>';
        inputField.placeholder = "Listening... (Click Stop to Send)";
        inputField.disabled = true;

        try {
            audioStream = await navigator.mediaDevices.getUserMedia({ audio: true });
            
            // Setup Visualizer
            audioContext = new (window.AudioContext || window.webkitAudioContext)();
            if (audioContext.state === 'suspended') {
                try { await audioContext.resume(); } catch (_) {}
            }
            const source = audioContext.createMediaStreamSource(audioStream);
            const analyser = audioContext.createAnalyser();
            analyser.fftSize = 256;
            source.connect(analyser);
            const bufferLength = analyser.frequencyBinCount;
            const dataArray = new Uint8Array(bufferLength);
            
            const visualizerContainer = document.getElementById('voice-visualizer');
            if (visualizerContainer) visualizerContainer.classList.remove('hidden');
            const bars = document.querySelectorAll('.voice-visualizer .bar');
            
            function drawVisualizer() {
                if (!isRecording) return;
                animationId = requestAnimationFrame(drawVisualizer);
                analyser.getByteFrequencyData(dataArray);
                let sum = 0;
                for (let i = 0; i < bufferLength; i++) sum += dataArray[i];
                let average = sum / bufferLength;
                
                if (bars.length > 0) {
                    const scaleBase = Math.max(0.2, (average / 128));
                    bars[0].style.transform = `scaleY(${Math.max(0.3, scaleBase * 0.8)})`;
                    bars[1].style.transform = `scaleY(${Math.max(0.4, scaleBase * 1.2)})`;
                    bars[2].style.transform = `scaleY(${Math.max(0.5, scaleBase * 1.5)})`;
                    bars[3].style.transform = `scaleY(${Math.max(0.4, scaleBase * 1.2)})`;
                    bars[4].style.transform = `scaleY(${Math.max(0.3, scaleBase * 0.8)})`;
                }
            }
            drawVisualizer();
            
            // Setup Direct PCM capture for zero-dependency WAV encoding
            const pcmProcessor = audioContext.createScriptProcessor ? audioContext.createScriptProcessor(4096, 1, 1) : null;
            const pcmBuffers = [];
            let muteGain = null;
            if (pcmProcessor) {
                pcmProcessor.onaudioprocess = (e) => {
                    if (!isRecording) return;
                    const input = e.inputBuffer.getChannelData(0);
                    pcmBuffers.push(new Float32Array(input));
                };
                muteGain = audioContext.createGain();
                muteGain.gain.value = 0;
                source.connect(pcmProcessor);
                pcmProcessor.connect(muteGain);
                muteGain.connect(audioContext.destination);
            }

            // Setup Media Recorder (fallback)
            mediaRecorder = new MediaRecorder(audioStream);
            audioChunks = [];
            
            mediaRecorder.ondataavailable = event => {
                if (event.data.size > 0) {
                    audioChunks.push(event.data);
                }
            };
            
            mediaRecorder.onstop = async () => {
                isRecording = false;
                micBtn.classList.remove('recording');
                micBtn.innerHTML = '<i class="fa-solid fa-microphone"></i>';
                
                if (pcmProcessor) {
                    try { pcmProcessor.disconnect(); } catch (_) {}
                }
                if (muteGain) {
                    try { muteGain.disconnect(); } catch (_) {}
                }
                const sampleRate = audioContext ? audioContext.sampleRate : 16000;
                if (audioStream) audioStream.getTracks().forEach(track => track.stop());
                if (audioContext) audioContext.close();
                cancelAnimationFrame(animationId);
                if (visualizerContainer) visualizerContainer.classList.add('hidden');
                
                if (window.electronAPI && window.electronAPI.hideWakePopup) {
                    window.electronAPI.hideWakePopup();
                }
                
                inputField.placeholder = "Processing voice...";
                
                function createWavBlob(pcmArrays, srcRate) {
                    let totalLen = 0;
                    for (const arr of pcmArrays) totalLen += arr.length;
                    if (totalLen === 0) return null;
                    const fullPcm = new Float32Array(totalLen);
                    let offset = 0;
                    for (const arr of pcmArrays) {
                        fullPcm.set(arr, offset);
                        offset += arr.length;
                    }
                    
                    let finalSamples = fullPcm;
                    const targetRate = 16000;
                    if (srcRate && srcRate !== targetRate) {
                        const targetLen = Math.round(fullPcm.length * targetRate / srcRate);
                        finalSamples = new Float32Array(targetLen);
                        for (let i = 0; i < targetLen; i++) {
                            const srcIdx = (i * (fullPcm.length - 1)) / (targetLen - 1);
                            const low = Math.floor(srcIdx);
                            const high = Math.min(low + 1, fullPcm.length - 1);
                            const weight = srcIdx - low;
                            finalSamples[i] = fullPcm[low] * (1 - weight) + fullPcm[high] * weight;
                        }
                    }
                    
                    const buffer = new ArrayBuffer(44 + finalSamples.length * 2);
                    const view = new DataView(buffer);
                    function writeStr(offset, str) {
                        for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i));
                    }
                    writeStr(0, 'RIFF');
                    view.setUint32(4, 36 + finalSamples.length * 2, true);
                    writeStr(8, 'WAVE');
                    writeStr(12, 'fmt ');
                    view.setUint32(16, 16, true);
                    view.setUint16(20, 1, true); // PCM format
                    view.setUint16(22, 1, true); // Mono
                    view.setUint32(24, targetRate, true);
                    view.setUint32(28, targetRate * 2, true);
                    view.setUint16(32, 2, true);
                    view.setUint16(34, 16, true);
                    writeStr(36, 'data');
                    view.setUint32(40, finalSamples.length * 2, true);
                    
                    let pcmOffset = 44;
                    for (let i = 0; i < finalSamples.length; i++, pcmOffset += 2) {
                        const s = Math.max(-1, Math.min(1, finalSamples[i]));
                        view.setInt16(pcmOffset, s < 0 ? s * 0x8000 : s * 0x7FFF, true);
                    }
                    return new Blob([view], { type: 'audio/wav' });
                }

                let finalBlob = createWavBlob(pcmBuffers, sampleRate);
                if (!finalBlob || finalBlob.size <= 2000) {
                    if (audioChunks.length > 0) {
                        try {
                            const rawBlob = new Blob(audioChunks, { type: 'audio/webm' });
                            const arrayBuffer = await rawBlob.arrayBuffer();
                            const decodeCtx = new (window.AudioContext || window.webkitAudioContext)();
                            const decoded = await decodeCtx.decodeAudioData(arrayBuffer);
                            const channelData = decoded.getChannelData(0);
                            finalBlob = createWavBlob([channelData], decoded.sampleRate);
                            decodeCtx.close();
                        } catch (decErr) {
                            console.warn('[Voice] decodeAudioData fallback notice:', decErr);
                        }
                    }
                }

                const formData = new FormData();
                if (finalBlob && finalBlob.size > 1000) {
                    formData.append("audio", finalBlob, "voice.wav");
                } else {
                    const audioBlob = new Blob(audioChunks, { type: 'audio/webm' });
                    formData.append("audio", audioBlob, "voice.webm");
                }
                
                try {
                    const response = await fetch('http://127.0.0.1:8932/api/voice_upload', {
                        method: 'POST',
                        body: formData
                    });
                    const data = await response.json();
                    
                    if (data.text) {
                        inputField.value = data.text;
                        sendText(true);
                    } else {
                        showToast(data.error || "Did not catch that. Please try again.", "error");
                    }
                } catch (e) {
                    showToast("Voice upload failed.", "error");
                }
                
                inputField.placeholder = "Ask Anything...";
                inputField.disabled = false;
                inputField.focus();
                window.scrollToBottom();
            };
            
            mediaRecorder.start();
        } catch (err) {
            isRecording = false;
            micBtn.classList.remove('recording');
            micBtn.innerHTML = '<i class="fa-solid fa-microphone"></i>';
            inputField.placeholder = "Ask Anything...";
            inputField.disabled = false;
            console.error("Microphone access denied", err);
            showToast("Microphone access denied.", "error");
        }
    }

    // New Functionalities
    window.clearChat = async function() {
        if (typeof window.renderPlanDialogue === 'function') {
            window.renderPlanDialogue([]);
        }
        revokeBlobList(_activeChatBlobUrls);
        chatHistory.innerHTML = "";
        try {
            await fetch('http://127.0.0.1:8932/api/history/new', { method: 'POST' });
        } catch(e) {}
        addMessage('AI', 'Memory cleared. How can I assist you now?');
        showToast("Memory cleared successfully", "success");
    };

    window.killAudio = async function() {
        await fetch('http://127.0.0.1:8932/api/kill_audio', { method: 'POST' });
        showToast("Audio playback stopped", "success");
        
    };

    window.showToast = function(message, type = "info") {
        message = String(message).replace(/—/g, '-').replace(/–/g, '-');
        let container = document.getElementById('toast-container');
        if (!container) {
            container = document.createElement('div');
            container.id = 'toast-container';
            container.style.position = 'fixed';
            container.style.bottom = '20px';
            container.style.right = '20px';
            container.style.zIndex = '9999';
            container.style.display = 'flex';
            container.style.flexDirection = 'column';
            container.style.gap = '10px';
            document.body.appendChild(container);
        }
        
        const toast = document.createElement('div');
        toast.className = `toast toast-${type}`;
        
        let icon = '<i class="fa-solid fa-circle-info"></i>';
        if (type === 'error') icon = '<i class="fa-solid fa-triangle-exclamation"></i>';
        if (type === 'success') icon = '<i class="fa-solid fa-circle-check"></i>';
        
        toast.innerHTML = `${icon} <span>${message}</span>`;
        container.appendChild(toast);
        
        setTimeout(() => {
            toast.classList.add('fade-out');
            setTimeout(() => {
                if (toast.parentNode === container) {
                    container.removeChild(toast);
                }
            }, 400); // Wait for animation to finish
        }, 3000); // Show for 3 seconds
    };

    window.godModeEnabled = false;
    window.toggleGodMode = async function() {
        window.godModeEnabled = !window.godModeEnabled;
        const btn = document.getElementById('godModeBtn');
        if (window.godModeEnabled) {
            btn.innerHTML = '<i class="fa-solid fa-skull"></i> God Mode: ON';
            btn.style.color = '#ff4444';
            btn.style.borderColor = '#ff4444';
            btn.style.textShadow = '0 0 10px rgba(255, 68, 68, 0.5)';
            
            // Show toast for 4 seconds
            const container = document.getElementById('toast-container');
            if (container) {
                const toast = document.createElement('div');
                toast.className = 'toast danger';
                toast.innerHTML = '<i class="fa-solid fa-triangle-exclamation"></i> Note: this might resolve in infinite loop and destruction';
                container.appendChild(toast);
                setTimeout(() => {
                    toast.classList.add('hide');
                    setTimeout(() => {
                        if (toast.parentNode === container) container.removeChild(toast);
                    }, 400);
                }, 4000);
            }
        } else {
            btn.innerHTML = '<i class="fa-solid fa-skull"></i> God Mode: OFF';
            btn.style.color = '';
            btn.style.borderColor = '';
            btn.style.textShadow = '';
        }
        
        // Notify backend
        await fetch('http://127.0.0.1:8932/api/trigger', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ action: 'toggle_god_mode', state: window.godModeEnabled })
        });
    };

    window.triggerAction = async function(action) {
        let promptText = "";
        if (action === 'music' || action === 'Play Music') {
            promptText = "Play music";
        } else if (action === 'browser' || action === 'Web Search') {
            promptText = "Open browser to search the web";
        } else if (action === 'calculator' || action === 'Calculator') {
            promptText = "Open calculator";
        } else {
            promptText = String(action);
        }

        // 1. Direct backend trigger for instantaneous OS action launch
        try {
            fetch('http://127.0.0.1:8932/api/trigger', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: action })
            }).catch(() => {});
        } catch(e) {}

        // 2. Populate chat input and submit to seamlessly transition to chat mode
        if (inputField) {
            inputField.value = promptText;
            if (typeof sendText === 'function') {
                await sendText(false);
            }
        }
    };

    let _sysStatsFailCount = 0;
    async function fetchSystemStats() {
        if (document.hidden) return;
        try {
            const res = await fetch('http://127.0.0.1:8932/api/system');
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const data = await res.json();
            _sysStatsFailCount = 0;
            const bootPanel = document.getElementById('boot-failure-panel');
            if (bootPanel) bootPanel.remove();
            if (window.socket && !window.socket.connected && typeof window.socket.connect === 'function') {
                try { window.socket.connect(); } catch (_) {}
            }
            document.getElementById('cpu-val').innerText = `${data.cpu.toFixed(1)}%`;
            document.getElementById('cpu-fill').style.width = `${data.cpu}%`;
            document.getElementById('ram-val').innerText = `${data.ram.toFixed(1)}%`;
            document.getElementById('ram-fill').style.width = `${data.ram}%`;
            document.getElementById('swap-val').innerText = `${data.swap.toFixed(1)}%`;
            document.getElementById('swap-fill').style.width = `${data.swap}%`;
            document.getElementById('net-down').innerText = data.download;
            document.getElementById('net-up').innerText = data.upload;
            
            const list = document.getElementById('process-list');
            list.innerHTML = "";
            if (data.top_processes && data.top_processes.length > 0) {
                data.top_processes.forEach(proc => {
                    const li = document.createElement('li');
                    li.innerHTML = `<strong>${proc.name}</strong> <span style="float:right;">${proc.cpu}% CPU | ${proc.mem}% RAM</span>`;
                    list.appendChild(li);
                });
            } else {
                list.innerHTML = "<li>No processes found.</li>";
            }
        } catch (e) {
            _sysStatsFailCount += 1;
            if (_sysStatsFailCount >= 2) {
                const list = document.getElementById('process-list');
                if (list) {
                    list.innerHTML = '<li style="color:#f87171;">Backend offline - click Reboot System or check startup log.</li>';
                }
            }
        }
    }

    // --- Settings Logic ---
    let settingsOpen = false;

    window.toggleSettings = function() {
        const chatContainer = document.querySelector('.chat-container');
        const settingsView = document.getElementById('settings-view');
        
        settingsOpen = !settingsOpen;
        if (settingsOpen) {
            if (typeof window.renderPlanDialogue === 'function') {
                window.renderPlanDialogue([]);
            }
            chatContainer.style.display = 'none';
            settingsView.style.display = 'block';
            loadSettings();
            loadSystemNotices(false);
        } else {
            settingsView.style.display = 'none';
            chatContainer.style.display = 'flex';
        }
    };

    let _latestDownloadUrl = '';

    window.showVersionGate = function(gate, downloadUrl) {
        let overlay = document.getElementById('version-gate-overlay');
        if (!overlay) {
            overlay = document.createElement('div');
            overlay.id = 'version-gate-overlay';
            overlay.style.cssText = 'position:fixed;inset:0;z-index:2147483000;display:flex;align-items:center;justify-content:center;padding:24px;background:rgba(9,9,11,0.94);backdrop-filter:blur(8px);';
            overlay.innerHTML = `<div style="width:100%;max-width:470px;background:#18181b;border:1px solid #3f3f46;border-radius:16px;padding:26px;box-shadow:0 24px 60px rgba(0,0,0,0.6);">
                <div style="display:flex;align-items:center;gap:10px;margin-bottom:14px;">
                    <i class="fa-solid fa-circle-exclamation" style="color:#f59e0b;font-size:18px;"></i>
                    <strong style="color:#fafafa;font-size:16px;">Update Required</strong>
                </div>
                <div id="version-gate-message" style="color:#d4d4d8;font-size:13.5px;line-height:1.55;margin-bottom:8px;"></div>
                <div id="version-gate-version" style="color:#71717a;font-size:12px;margin-bottom:20px;"></div>
                <div style="display:flex;gap:10px;">
                    <button id="version-gate-download" style="flex:1;background:#fafafa;color:#18181b;border:none;border-radius:10px;padding:11px 16px;font-size:13.5px;font-weight:600;cursor:pointer;">Download Update</button>
                    <button id="version-gate-retry" style="background:transparent;color:#a1a1aa;border:1px solid #3f3f46;border-radius:10px;padding:11px 16px;font-size:13.5px;cursor:pointer;">Retry</button>
                </div>
            </div>`;
            document.body.appendChild(overlay);
            const dlBtn = document.getElementById('version-gate-download');
            const retryBtn = document.getElementById('version-gate-retry');
            if (dlBtn) dlBtn.onclick = () => {
                const url = overlay.dataset.url || 'https://github.com/Tilux01/TiluxASM/releases/latest';
                if (url) _latestDownloadUrl = url;
                if (typeof window.openUpdateDownload === 'function' && _latestDownloadUrl) window.openUpdateDownload();
                else window.open(url, '_blank');
            };
            if (retryBtn) retryBtn.onclick = async () => {
                const res = await fetch('http://127.0.0.1:8932/api/version_gate?force=1', { cache: 'no-store' }).catch(() => null);
                const fresh = res && res.ok ? await res.json().catch(() => null) : null;
                if (fresh && !fresh.blocked) {
                    overlay.remove();
                    showToast('This version is active again.', 'success');
                } else {
                    showToast('Still blocked. Update to continue using Tilux ASM.', 'info');
                }
            };
        }
        overlay.dataset.url = downloadUrl || '';
        const msgEl = document.getElementById('version-gate-message');
        const verEl = document.getElementById('version-gate-version');
        if (msgEl) msgEl.textContent = gate.message || 'This build of Tilux ASM is retired. Download the latest version to continue.';
        if (verEl) verEl.textContent = `Installed v${gate.current_version || ''}` + (gate.min_supported ? ` - minimum supported v${gate.min_supported}` : '');
    };

    window.renderSystemNoticesUI = function(summary) {
        if (!summary || typeof summary !== 'object') return;
        const badge = document.getElementById('settings-notifier-badge');
        const verPill = document.getElementById('app-version-pill');
        const aiPill = document.getElementById('health-ai-pill');
        const micPill = document.getElementById('health-mic-pill');
        const tunPill = document.getElementById('health-tunnel-pill');
        const updBanner = document.getElementById('update-available-banner');
        const updTitle = document.getElementById('update-banner-title');
        const updNotes = document.getElementById('update-banner-notes');
        const feed = document.getElementById('system-notices-feed');
        const clearBtn = document.getElementById('btnClearNotices');

        if (verPill && summary.version) {
            verPill.textContent = `v${summary.version}`;
        }

        const upd = summary.update_info || {};
        const hasUpdate = Boolean(upd.has_update);
        if (updBanner) {
            if (hasUpdate) {
                updBanner.style.display = 'flex';
                _latestDownloadUrl = upd.download_url || '';
                if (updTitle) updTitle.textContent = `Update Ready: v${upd.latest_version} (${summary.os || ''} ${summary.arch || ''})`;
                if (updNotes) updNotes.textContent = upd.release_notes || 'Bug fixes, performance enhancements, and stability improvements.';
            } else {
                updBanner.style.display = 'none';
                _latestDownloadUrl = '';
            }
        }

        const gate = summary.version_gate || {};
        if (gate.blocked) {
            window.showVersionGate(gate, upd.download_url || `https://github.com/Tilux01/TiluxASM/releases/latest`);
        }

        const health = summary.health || {};
        if (aiPill) {
            const ok = (health.ai_service || 'operational') === 'operational';
            aiPill.className = `health-chip ${ok ? 'ok' : 'warn'}`;
            aiPill.innerHTML = `<i class="fa-solid fa-microchip"></i> AI: ${escapeHtml(ok ? 'Operational' : (health.ai_service === 'maintenance' ? 'Maintenance' : 'Issue Detected'))}`;
        }
        if (micPill) {
            const ww = String(health.wake_word || 'stopped');
            const ok = ww === 'listening' || ww === 'paused';
            micPill.className = `health-chip ${ok ? 'ok' : 'warn'}`;
            micPill.innerHTML = `<i class="fa-solid fa-microphone"></i> Wake Word: ${escapeHtml(ww.slice(0, 42))}`;
        }
        if (tunPill) {
            const ok = Boolean(health.tunnel_connected);
            tunPill.className = `health-chip ${ok ? 'ok' : ''}`;
            tunPill.innerHTML = `<i class="fa-solid fa-globe"></i> Remote: ${escapeHtml(ok ? 'Tunnel Online' : 'LAN Only / Reconnecting')}`;
        }

        const localNotices = Array.isArray(summary.notices) ? summary.notices : [];

        if (clearBtn) {
            clearBtn.style.display = localNotices.length > 0 ? 'inline-flex' : 'none';
        }

        if (feed) {
            if (localNotices.length === 0) {
                feed.innerHTML = `<div style="font-size: 12px; color: #71717a;">${hasUpdate ? 'A new release is ready above.' : 'Everything is up to date. No active errors or alerts.'}</div>`;
            } else {
                feed.innerHTML = localNotices.map(item => {
                    const lvl = (item.level || 'info').toLowerCase();
                    const cls = (lvl === 'error' || lvl === 'warning' || lvl === 'info') ? lvl : 'info';
                    const color = cls === 'error' ? '#fca5a5' : (cls === 'warning' ? '#fcd34d' : '#e4e4e7');
                    return `<div class="notice-item ${cls}">
                        <div style="display:flex;justify-content:space-between;gap:8px;margin-bottom:3px;">
                            <strong style="color:${color};">${escapeHtml(item.title || 'Notice')}</strong>
                            <span style="color:#71717a;font-size:11px;">${escapeHtml(item.time_label || '')}</span>
                        </div>
                        <div style="color:#d4d4d8;line-height:1.4;">${escapeHtml(item.message || '')}</div>
                    </div>`;
                }).join('');
            }
        }

        if (badge) {
            const count = Number(summary.unread_count || 0) + (hasUpdate ? 1 : 0);
            if (count > 0 || summary.has_alert) {
                badge.style.display = 'inline-flex';
                badge.textContent = count > 0 ? String(count > 9 ? '9+' : count) : '!';
                badge.classList.toggle('is-update', hasUpdate && count === 1);
            } else {
                badge.style.display = 'none';
            }
        }
    };

    async function loadSystemNotices(force = false) {
        try {
            const res = await fetch(`http://127.0.0.1:8932/api/system_notices${force ? '?force=1' : ''}`, { cache: 'no-store' });
            if (!res.ok) return null;
            const summary = await res.json();
            window.renderSystemNoticesUI(summary);
            if (settingsOpen && Number(summary.unread_count || 0) > 0) {
                fetch('http://127.0.0.1:8932/api/system_notices/clear', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ action: 'mark_read' })
                }).catch(() => {});
            }
            return summary;
        } catch (_) {
            return null;
        }
    }

    window.checkAppUpdates = async function(force = true) {
        const btn = document.getElementById('btnCheckUpdates');
        if (btn) btn.disabled = true;
        const summary = await loadSystemNotices(force);
        if (btn) btn.disabled = false;
        if (summary && summary.update_info) {
            if (summary.update_info.has_update) {
                showToast(`New version v${summary.update_info.latest_version} is available!`, 'info');
            } else if (summary.update_info.status === 'ok') {
                showToast(`You are on the latest version (v${summary.version}).`, 'success');
            } else {
                showToast('Could not reach update server right now.', 'info');
            }
        }
    };

    window.clearSystemNotices = async function() {
        try {
            const res = await fetch('http://127.0.0.1:8932/api/system_notices/clear', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: 'clear' })
            });
            const data = await res.json();
            if (data && data.summary) window.renderSystemNoticesUI(data.summary);
        } catch (_) {}
    };

    window.openUpdateDownload = async function() {
        if (!_latestDownloadUrl) return;
        const btn = document.getElementById('btnDownloadUpdate');
        const progWrap = document.getElementById('update-download-progress-wrap');
        const progFill = document.getElementById('update-progress-fill');
        const progLabel = document.getElementById('update-progress-label');

        if (window.electronAPI && typeof window.electronAPI.downloadAndOpenUpdate === 'function') {
            if (btn) btn.disabled = true;
            if (progWrap) progWrap.style.display = 'block';
            if (progFill) progFill.style.width = '8%';
            if (progLabel) progLabel.textContent = 'Connecting to GitHub Release...';
            try {
                const res = await window.electronAPI.downloadAndOpenUpdate(_latestDownloadUrl);
                if (res && res.status === 'opened_installer') {
                    if (progFill) progFill.style.width = '100%';
                    if (progLabel) progLabel.textContent = 'Download complete — launching installer.';
                    showToast('Update downloaded. Follow installer prompts to finish updating.', 'success');
                } else if (res && res.status === 'downloaded') {
                    if (progFill) progFill.style.width = '100%';
                    if (progLabel) progLabel.textContent = `Saved to Downloads: ${res.path || ''}`;
                    showToast('Update installer saved to your Downloads folder.', 'success');
                } else if (res && res.status === 'opened_browser') {
                    if (progWrap) progWrap.style.display = 'none';
                    showToast('Opened release page in browser.', 'info');
                } else {
                    if (progWrap) progWrap.style.display = 'none';
                    showToast((res && res.message) ? res.message : 'Download failed; opening release page.', 'info');
                    window.open(_latestDownloadUrl, '_blank');
                }
            } catch (_) {
                if (progWrap) progWrap.style.display = 'none';
                window.open(_latestDownloadUrl, '_blank');
            } finally {
                if (btn) btn.disabled = false;
            }
            return;
        }
        window.open(_latestDownloadUrl, '_blank');
    };

    if (window.electronAPI && typeof window.electronAPI.onUpdateDownloadProgress === 'function') {
        window.electronAPI.onUpdateDownloadProgress((info) => {
            const progWrap = document.getElementById('update-download-progress-wrap');
            const progFill = document.getElementById('update-progress-fill');
            const progLabel = document.getElementById('update-progress-label');
            if (!progWrap) return;
            progWrap.style.display = 'block';
            if (progFill && typeof info.percent === 'number') {
                progFill.style.width = `${info.percent}%`;
            }
            if (progLabel) {
                progLabel.textContent = info.totalMB
                    ? `Downloading: ${info.receivedMB} MB / ${info.totalMB} MB (${info.percent || 0}%)`
                    : `Downloading: ${info.receivedMB || '0.0'} MB...`;
            }
        });
    }

    setTimeout(() => { loadSystemNotices(false); }, 3500);
    setInterval(() => { loadSystemNotices(false); }, 300000);

    window.fetchQrPair = async function() {
        try {
            const res = await fetch('http://127.0.0.1:8932/api/qr_pair');
            const data = await res.json();
            if (data.qr_image) {
                const qrImg = document.getElementById('qr-img');
                const qrLoading = document.getElementById('qr-loading');
                if (qrImg) {
                    qrImg.src = data.qr_image;
                    qrImg.style.display = 'block';
                }
                if (qrLoading) qrLoading.style.display = 'none';
                if (document.getElementById('remote-host-val')) document.getElementById('remote-host-val').innerText = data.host_id || data.ip;
                const tokenEl = document.getElementById('remote-token-val');
                if (tokenEl) {
                    tokenEl.dataset.token = data.token || '';
                    const revealed = tokenEl.dataset.revealed === 'true';
                    tokenEl.innerText = revealed ? (data.token || '') : '••••••••••••';
                }
            }
        } catch(e) {
            
        }
    };

    window.togglePairTokenVisibility = function() {
        const tokenEl = document.getElementById('remote-token-val');
        const btn = document.getElementById('toggle-pair-token-btn');
        if (!tokenEl) return;
        const nextRevealed = tokenEl.dataset.revealed !== 'true';
        tokenEl.dataset.revealed = String(nextRevealed);
        const rawTok = tokenEl.dataset.token || '';
        tokenEl.innerText = nextRevealed ? (rawTok || '...') : '••••••••••••';
        if (btn) btn.innerHTML = nextRevealed ? '<i class="fa-solid fa-eye-slash"></i>' : '<i class="fa-solid fa-eye"></i>';
    };

    window.copyPairToken = async function() {
        const tokenEl = document.getElementById('remote-token-val');
        const rawTok = tokenEl ? (tokenEl.dataset.token || '') : '';
        if (!rawTok) {
            showToast('Pair token not loaded yet.', 'info');
            return;
        }
        try {
            await navigator.clipboard.writeText(rawTok);
            showToast('Pair token copied to clipboard.', 'success');
        } catch (err) {
            showToast('Could not copy pair token.', 'error');
        }
    };

    window.regeneratePairToken = async function() {
        try {
            const res = await fetch('http://127.0.0.1:8932/api/regenerate_pair_token', { method: 'POST' });
            const data = await res.json();
            if (data.status === 'success') {
                await fetchQrPair();
                showToast('New Pair Token generated. Re-pair mobile devices if needed.', 'success');
            }
        } catch(e) {
            
        }
    };

    window.togglePassVisibility = function(inputId, btn) {
        const input = document.getElementById(inputId);
        if (!input) return;
        if (input.type === 'password') {
            input.type = 'text';
            if (btn) btn.innerHTML = '<i class="fa-solid fa-eye-slash"></i>';
        } else {
            input.type = 'password';
            if (btn) btn.innerHTML = '<i class="fa-solid fa-eye"></i>';
        }
    };

    async function loadSettings() {
        try {
            fetchQrPair();
            const res = await fetch('http://127.0.0.1:8932/api/settings', { cache: 'no-store' });
            const data = await res.json();
            
            // Check setup complete logic - auto-complete bundled setup
            if (data.setup_complete === false) {
                saveSettings({ setup_complete: true });
            }
            
            document.getElementById('tts-toggle').checked = data.tts_enabled;
            if (document.getElementById('wake-word-toggle')) {
                document.getElementById('wake-word-toggle').checked = data.wake_word_enabled !== undefined ? data.wake_word_enabled : true;
            }
            if (document.getElementById('fast-offline-stt-toggle')) {
                document.getElementById('fast-offline-stt-toggle').checked = Boolean(data.use_fast_offline_stt);
            }
            const voiceEl = document.getElementById('tts-voice');
            if (voiceEl) {
                let savedVoice = data.tts_voice || 'en-US-AriaNeural';
                const hasOpt = Array.from(voiceEl.options).some(o => o.value === savedVoice);
                voiceEl.value = hasOpt ? savedVoice : (voiceEl.options[0] ? voiceEl.options[0].value : 'en-US-AriaNeural');
            }
            
            if (document.getElementById('ai-tone')) {
                document.getElementById('ai-tone').value = data.ai_tone || 'Professional';
            }
            if (document.getElementById('sudo-pass-input')) {
                document.getElementById('sudo-pass-input').value = data.sudo_password || '';
            }
            let speed = data.tts_speed || '+20%';
            speed = parseInt(String(speed).replace('%', '').replace('+', ''), 10) || 20;
            if (document.getElementById('tts-speed')) {
                document.getElementById('tts-speed').value = speed;
            }
            const speedDisp = document.getElementById('speed-val-display');
            if (speedDisp) {
                speedDisp.innerText = (speed >= 0 ? '+' : '') + speed + '%';
            }
        } catch(e) {
            
        }
    }

    window.saveSettings = async function(additionalData = {}) {
        const speedVal = document.getElementById('tts-speed').value;
        let toneVal = 'Professional';
        if (document.getElementById('ai-tone') && document.getElementById('ai-tone').value) {
            toneVal = document.getElementById('ai-tone').value;
        }
        let sudoPassVal = '';
        if (document.getElementById('sudo-pass-input')) {
            sudoPassVal = document.getElementById('sudo-pass-input').value;
        }
        
        let data = {
            tts_enabled: document.getElementById('tts-toggle').checked,
            wake_word_enabled: document.getElementById('wake-word-toggle') ? document.getElementById('wake-word-toggle').checked : true,
            use_fast_offline_stt: document.getElementById('fast-offline-stt-toggle') ? document.getElementById('fast-offline-stt-toggle').checked : false,
            tts_voice: document.getElementById('tts-voice').value,
            tts_speed: (speedVal >= 0 ? '+' : '') + speedVal + '%',
            ai_tone: toneVal,
            sudo_password: sudoPassVal,
            ...additionalData
        };
        try {
            await fetch('http://127.0.0.1:8932/api/settings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(data)
            });

            // Sync non-sensitive settings to Firebase Realtime Database for current user
            if (window.currentUser && typeof firebase !== 'undefined') {
                try {
                    const cloudSafeSettings = { ...data };
                    delete cloudSafeSettings.sudo_password;
                    delete cloudSafeSettings.password;
                    firebase.database().ref('users/' + window.currentUser.uid + '/personal_data/settings').update(cloudSafeSettings);
                } catch(e) {}
            }
        } catch(e) {
            
        }
    };

    // Start background fetching (reduced frequency; skipped automatically while hidden)
    setInterval(fetchSystemStats, 5000);
    fetchSystemStats();

    window._dispatchDesktopChatText = function(promptTxt) {
        if (inputField) inputField.value = promptTxt;
        sendText(false);
    };

    let isCheckingWake = false;
    let wakeCheckTimeout = null;

    async function checkWakeWord() {
        // When Socket.IO is connected, wake_word_detected and open_chat_with_prompt push instantaneously with zero HTTP polling
        if (window.socket && window.socket.connected) {
            scheduleWakeCheck(5000);
            return;
        }
        if (isCheckingWake || isProcessingText) {
            scheduleWakeCheck(document.hidden ? 2500 : 1500);
            return;
        }
        isCheckingWake = true;
        try {
            const controller = new AbortController();
            const abortTimeout = setTimeout(() => controller.abort(), 1200);
            const res = await fetch('http://127.0.0.1:8932/api/wake_word', {
                signal: controller.signal,
                cache: 'no-store'
            });
            clearTimeout(abortTimeout);
            const data = await res.json();

            if (data.open_chat_prompt) {
                await fetch('http://127.0.0.1:8932/api/wake_word', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ clear_open_chat: true })
                });
                if (window.electronAPI && window.electronAPI.openChatWithPrompt) {
                    window.electronAPI.openChatWithPrompt(data.open_chat_prompt);
                }
                inputField.value = data.open_chat_prompt;
                sendText(false);
                isCheckingWake = false;
                scheduleWakeCheck(1500);
                return;
            }

            if (data.triggered) {
                await fetch('http://127.0.0.1:8932/api/wake_word', {method: 'POST'});
                if (window.electronAPI && window.electronAPI.showWakePopup) {
                    window.electronAPI.showWakePopup();
                }
            }
        } catch(e) {
        } finally {
            isCheckingWake = false;
            scheduleWakeCheck(5000);
        }
    }

    function scheduleWakeCheck(delayMs) {
        if (wakeCheckTimeout) clearTimeout(wakeCheckTimeout);
        wakeCheckTimeout = setTimeout(checkWakeWord, delayMs);
    }
    scheduleWakeCheck(2000);

    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) {
            fetchSystemStats();
            updateDesktopBillingStatus();
            if (!window.socket || !window.socket.connected) {
                scheduleWakeCheck(100);
            }
        }
    });


    // --- Zero-Token Chat-Context Inline Ghost Autocomplete (Tab to Accept) ---
    const ghostEl = document.getElementById('user-input-ghost');
    let _activeGhostSuffix = '';
    let _ghostDismissedFor = null;

    function _cleanSuggestionText(str, maxLen = 84) {
        const clean = String(str || '').replace(/\s+/g, ' ').trim();
        if (!clean || clean.length > maxLen) return '';
        return clean;
    }

    function _buildChatContextSuggestions() {
        const historyRoot = document.getElementById('chat-history');
        if (!historyRoot || historyRoot.classList.contains('hidden')) {
            return { emptyStarter: '', candidates: [] };
        }

        const allMsgs = Array.from(historyRoot.querySelectorAll('.message'));
        if (allMsgs.length === 0) {
            return { emptyStarter: '', candidates: [] };
        }

        const recentMsgs = allMsgs.slice(-6);
        const aiMsgs = recentMsgs.filter(m => m.classList.contains('ai'));
        const userMsgs = recentMsgs.filter(m => m.classList.contains('user'));
        const lastAi = aiMsgs.length ? aiMsgs[aiMsgs.length - 1] : null;
        const lastAiContent = lastAi ? lastAi.querySelector('.msg-content') : null;
        const lastAiText = lastAiContent ? (lastAiContent.innerText || lastAiContent.textContent || '') : '';

        const candidates = [];
        const seen = new Set();
        const pushUnique = (txt) => {
            const c = _cleanSuggestionText(txt);
            if (!c) return;
            const k = c.toLowerCase();
            if (!seen.has(k)) {
                seen.add(k);
                candidates.push(c);
            }
        };

        // 1. Direct answers to questions / offers in the latest AI message
        if (lastAiText) {
            const offerRegex = /(?:would you like me to|do you want me to|should i|want me to|shall i|can i|let me know if you(?:'d| would)? like (?:me )?to)\s+([^?.!\n]{6,85})/gi;
            let m;
            while ((m = offerRegex.exec(lastAiText)) !== null) {
                const action = m[1].replace(/[.,:;]+$/, '').trim();
                if (action) {
                    pushUnique(`Yes, ${action}`);
                    pushUnique(`Yes, go ahead and ${action}`);
                    pushUnique(`No, instead `);
                }
            }

            // Bullet / numbered next steps offered in the latest AI reply
            const lines = lastAiText.split('\n').map(l => l.trim()).filter(Boolean);
            for (const line of lines) {
                const stepMatch = line.match(/^(?:\d+[.)]|[-*•])\s+(.{6,85})$/);
                if (stepMatch && stepMatch[1]) {
                    const item = stepMatch[1].replace(/[`*_]+/g, '').replace(/[.:;]+$/, '').trim();
                    if (item && !item.toLowerCase().startsWith('http')) {
                        pushUnique(`Go ahead with: ${item}`);
                        pushUnique(item);
                    }
                }
            }

            // Error / failure follow-ups if latest AI response mentioned an error
            if (/\b(?:error|failed|exception|traceback|bug|issue|warning)\b/i.test(lastAiText)) {
                pushUnique('Fix this error and verify it works');
                pushUnique('Explain why that failed');
            }
        }

        // 2. Concrete files, commands, symbols, and URLs discussed in recent messages
        const codeTokens = [];
        const fileTokens = [];
        const urlTokens = [];
        const combinedText = recentMsgs
            .map(m => (m.dataset && m.dataset.rawPrompt) ? m.dataset.rawPrompt : (m.innerText || m.textContent || ''))
            .join('\n');

        recentMsgs.forEach(m => {
            m.querySelectorAll('code').forEach(el => {
                const t = (el.textContent || '').trim();
                if (t.length >= 3 && t.length <= 64 && !t.includes('\n')) {
                    codeTokens.push(t);
                }
            });
        });

        const fileMatches = combinedText.match(/\b[\w.-]+\.(?:py|js|ts|tsx|jsx|html|css|json|md|sh|yml|yaml|txt|xml|env|sql|pdf)\b/gi) || [];
        fileMatches.forEach(f => fileTokens.push(f));

        const urlMatches = combinedText.match(/https?:\/\/[^\s<>)"']{8,75}/gi) || [];
        urlMatches.forEach(u => urlTokens.push(u.replace(/[.,;]+$/, '')));

        const uniqueFiles = [...new Set(fileTokens.reverse())].slice(0, 5);
        const uniqueUrls = [...new Set(urlTokens.reverse())].slice(0, 3);
        const uniqueCode = [...new Set(codeTokens.reverse())].slice(0, 6);

        for (const f of uniqueFiles) {
            pushUnique(`Update ${f} to `);
            pushUnique(`Explain what changed in ${f}`);
            pushUnique(`Check ${f} for errors`);
            pushUnique(`Undo the changes in ${f}`);
        }
        for (const u of uniqueUrls) {
            pushUnique(`Open ${u} and check it`);
            pushUnique(`Verify ${u}`);
        }
        for (const c of uniqueCode) {
            if (/^(?:npm|git|python|pytest|node|curl|pip|docker|vercel)\b/i.test(c)) {
                pushUnique(`Run ${c}`);
            } else {
                pushUnique(`Explain ${c} in detail`);
                pushUnique(`Update ${c} to `);
            }
        }

        // 3. Recent user prompts in this same chat (for quick refinement / repetition)
        for (let i = userMsgs.length - 1; i >= 0; i--) {
            const rawPrompt = (userMsgs[i].dataset && userMsgs[i].dataset.rawPrompt) || '';
            if (rawPrompt.trim()) pushUnique(rawPrompt);
        }

        // 4. Contextual phrases & keywords from the live chat for inline mid-sentence completion
        const chatPhrases = new Set();
        const sentences = combinedText.split(/[\n.!?;]+/).map(s => s.trim()).filter(s => s.length >= 8 && s.length <= 90);
        for (let i = sentences.length - 1; i >= 0 && chatPhrases.size < 40; i--) {
            const s = sentences[i].replace(/[`*_#]+/g, '').trim();
            if (s.length >= 8 && s.length <= 80) chatPhrases.add(s);
        }
        const words = combinedText.match(/\b[A-Za-z_][A-Za-z0-9_./-]{3,38}\b/g) || [];
        for (let i = words.length - 1; i >= 0 && chatPhrases.size < 90; i--) {
            chatPhrases.add(words[i]);
        }
        for (const p of chatPhrases) {
            pushUnique(p);
        }

        const emptyStarter = candidates.length > 0 ? candidates[0] : '';
        return { emptyStarter, candidates };
    }

    window.recordPromptHistory = function() {
        // Prompts are read live from the active #chat-history conversation (zero cross-chat generic noise)
    };

    function _findGhostSuffix(rawValue) {
        if (!inputField || inputField.disabled || isProcessingText || isRecording) return '';
        if (_ghostDismissedFor !== null && _ghostDismissedFor === rawValue) return '';
        if (inputField.selectionStart !== rawValue.length || inputField.selectionEnd !== rawValue.length) return '';

        const ctx = _buildChatContextSuggestions();
        if (ctx.candidates.length === 0) return '';

        // Empty + focused: show the top contextual follow-up from the current chat
        if (rawValue.length === 0) {
            if (document.activeElement !== inputField) return '';
            const ph = (inputField.placeholder || '').toLowerCase();
            if (ph.includes('authentication') || ph.includes('listening') || ph.includes('processing')) return '';
            return ctx.emptyStarter;
        }

        const lowerRaw = rawValue.toLowerCase();
        if (!rawValue.trimStart()) return '';

        // 1. Direct prefix match against contextual follow-ups & chat entities
        for (const candidate of ctx.candidates) {
            if (candidate.length > rawValue.length && candidate.toLowerCase().startsWith(lowerRaw)) {
                return candidate.slice(rawValue.length);
            }
        }

        // 2. Match current partial word/clause at the tail of what the user is typing against chat entities/phrases
        const tailMatch = rawValue.match(/([A-Za-z0-9_./-]{2,})$/);
        if (tailMatch && tailMatch[1]) {
            const tail = tailMatch[1];
            const lowerTail = tail.toLowerCase();
            for (const candidate of ctx.candidates) {
                if (candidate.length > tail.length && candidate.toLowerCase().startsWith(lowerTail)) {
                    return candidate.slice(tail.length);
                }
            }
        }

        return '';
    }

    function _syncInputAndGhostHeight() {
        inputField.style.height = 'auto';
        const ghostHeight = ghostEl && _activeGhostSuffix ? ghostEl.scrollHeight : 0;
        const targetHeight = Math.min(150, Math.max(24, inputField.scrollHeight, ghostHeight));
        inputField.style.height = targetHeight + 'px';
        if (ghostEl) {
            ghostEl.scrollTop = inputField.scrollTop;
        }
    }

    function _renderGhostSuggestion() {
        if (!ghostEl || !inputField) return;
        const raw = inputField.value || '';
        if (_ghostDismissedFor !== null && _ghostDismissedFor !== raw) {
            _ghostDismissedFor = null;
        }

        const suffix = _findGhostSuffix(raw);
        _activeGhostSuffix = suffix;
        ghostEl.innerHTML = '';

        if (!suffix) {
            inputField.classList.remove('has-ghost');
            _syncInputAndGhostHeight();
            return;
        }

        inputField.classList.add('has-ghost');

        const prefixSpan = document.createElement('span');
        prefixSpan.className = 'ghost-prefix';
        prefixSpan.textContent = raw;

        const suffixSpan = document.createElement('span');
        suffixSpan.className = 'ghost-suffix';
        suffixSpan.textContent = suffix;

        const tabPill = document.createElement('span');
        tabPill.className = 'ghost-tab-pill';
        tabPill.textContent = 'Tab';

        ghostEl.appendChild(prefixSpan);
        ghostEl.appendChild(suffixSpan);
        ghostEl.appendChild(tabPill);
        _syncInputAndGhostHeight();
    }

    window.refreshGhostSuggestion = _renderGhostSuggestion;

    window.clearGhostSuggestion = function() {
        _activeGhostSuffix = '';
        _ghostDismissedFor = null;
        if (ghostEl) ghostEl.innerHTML = '';
        if (inputField) {
            inputField.classList.remove('has-ghost');
            inputField.style.height = 'auto';
            inputField.style.height = Math.min(150, Math.max(24, inputField.scrollHeight)) + 'px';
        }
    };

    function _acceptGhostSuggestion() {
        if (!_activeGhostSuffix || !inputField || inputField.disabled) return false;
        const nextVal = (inputField.value || '') + _activeGhostSuffix;
        inputField.value = nextVal;
        _activeGhostSuffix = '';
        _ghostDismissedFor = null;
        inputField.setSelectionRange(nextVal.length, nextVal.length);
        _renderGhostSuggestion();
        return true;
    }

    // Event Listeners
    sendBtn.addEventListener('click', (e) => {
        if (e) e.preventDefault();
        if (isProcessingText) stopGeneration();
        else sendText();
    });
    inputField.addEventListener('keydown', (e) => {
        if (e.key === 'Tab' && !e.shiftKey && !e.ctrlKey && !e.altKey && !e.metaKey && _activeGhostSuffix) {
            e.preventDefault();
            _acceptGhostSuggestion();
            return;
        }
        if (
            e.key === 'ArrowRight' &&
            !e.shiftKey && !e.ctrlKey && !e.altKey && !e.metaKey &&
            _activeGhostSuffix &&
            inputField.value.length > 0 &&
            inputField.selectionStart === inputField.value.length &&
            inputField.selectionEnd === inputField.value.length
        ) {
            e.preventDefault();
            _acceptGhostSuggestion();
            return;
        }
        if (e.key === 'Escape' && _activeGhostSuffix) {
            e.preventDefault();
            _ghostDismissedFor = inputField.value || '';
            _renderGhostSuggestion();
            return;
        }
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            sendText();
        }
    });

    inputField.addEventListener('input', _renderGhostSuggestion);
    inputField.addEventListener('keyup', (e) => {
        if (e.key === 'ArrowLeft' || e.key === 'ArrowRight' || e.key === 'Home' || e.key === 'End') {
            _renderGhostSuggestion();
        }
    });
    inputField.addEventListener('click', _renderGhostSuggestion);
    inputField.addEventListener('focus', _renderGhostSuggestion);
    inputField.addEventListener('blur', () => window.clearGhostSuggestion());
    inputField.addEventListener('scroll', () => {
        if (ghostEl) ghostEl.scrollTop = inputField.scrollTop;
    });
    micBtn.addEventListener('click', startVoice);

    // --- SETUP WIZARD LOGIC ---
    let selectedTone = 'Professional';

    window.nextWizardStep = function(stepNum) {
        document.querySelectorAll('.wizard-step').forEach(el => el.classList.remove('active'));
        document.getElementById('wizard-step-' + stepNum).classList.add('active');
    };

    window.selectToneCard = function(el, tone) {
        document.querySelectorAll('.tone-card').forEach(c => c.classList.remove('selected'));
        el.classList.add('selected');
        selectedTone = tone;
    };

    window.startInstallation = function() {
        // Save the tone first
        if (document.getElementById('ai-tone')) document.getElementById('ai-tone').value = selectedTone;
        saveSettings({ setup_complete: true });
        
        // In bundled distributions, all AI engines & models are already pre-packaged
        nextWizardStep(4);
    };

    window.finishWizard = function() {
        // Just hide the wizard, settings were already saved as complete by the backend
        document.getElementById('setup-wizard').style.display = 'none';
        showToast("Setup complete! Tilux is ready.", "success");
        loadSettings(); // Refresh UI
    };

    // --- DESKTOP STRICT FIREBASE AUTH GATE & PERSONAL DATA SYNC ENGINE ---
    const desktopAuthOverlay = document.getElementById('desktop-auth-overlay');
    const authErrorMsg = document.getElementById('auth-error-msg');
    const authErrorText = document.getElementById('auth-error-text');
    const otpErrorMsg = document.getElementById('otp-error-msg');
    const otpErrorText = document.getElementById('otp-error-text');
    let currentAuthMode = 'register'; // Glitch Fix: Start with 'register' to match default HTML view
    let pendingAuth = { mode: null, fname: '', lname: '', email: '', pass: '' };
    let otpCountdownInterval = null;
    window.currentUser = null;
    
    // Initialize Firebase in Electron Client
    const firebaseConfig = {
      apiKey: "AIzaSyAQ1ffdL36D8Bw3xA4fOj1boPJlqhPR4p4",
      authDomain: "tiluxasm.firebaseapp.com",
      databaseURL: "https://tiluxasm-default-rtdb.firebaseio.com",
      projectId: "tiluxasm",
      storageBucket: "tiluxasm.firebasestorage.app",
      messagingSenderId: "686558431377",
      appId: "1:686558431377:web:64786056989860a2039730",
      measurementId: "G-Q7Y0B754HX"
    };

    if (typeof firebase !== 'undefined' && !firebase.apps.length) {
      firebase.initializeApp(firebaseConfig);
    }

    // Friendly Human Error Sanitizer (Never display raw Firebase codes or messages)
    function sanitizeFirebaseError(err) {
      if (!err) return "An unexpected error occurred. Please try again.";
      const code = (err.code || "").toLowerCase();
      const msg = (err.message || "").toLowerCase();

      if (code === 'auth/invalid-credential' || code === 'auth/user-not-found' || code === 'auth/wrong-password') {
        return "Invalid email or password. Please verify your details and try again.";
      }
      if (code === 'auth/email-already-in-use') {
        return "An account with this email address already exists. Please log in instead.";
      }
      if (code === 'auth/weak-password') {
        return "Password is too weak. Please choose a password with at least 6 characters.";
      }
      if (code === 'auth/invalid-email') {
        return "Please enter a valid email address.";
      }
      if (code === 'auth/too-many-requests') {
        return "Too many attempts. For security reasons, please wait a minute before trying again.";
      }
      if (code === 'auth/network-request-failed' || msg.includes('network')) {
        return "Network connection issue. Please check your internet connection.";
      }
      if (code === 'auth/popup-closed-by-user' || msg.includes('closed by user')) {
        return "Sign-in was cancelled before completion.";
      }
      if (code === 'auth/popup-blocked') {
        return "The login popup was blocked. Please allow popups and try again.";
      }
      if (code === 'auth/cancelled-popup-request') {
        return "Sign-in attempt was interrupted. Please try again.";
      }
      if (code === 'auth/account-exists-with-different-credential') {
        return "An account already exists with the same email using a different sign-in method.";
      }
      if (code === 'auth/operation-not-allowed') {
        return "This sign-in method is currently disabled. Please sign in with email and password.";
      }
      
      return "Authentication failed. Please verify your details and try again.";
    }
    window.showAuthOverlay = function() {
      if (desktopAuthOverlay) desktopAuthOverlay.style.display = 'flex';
    };

    window.hideAuthOverlay = function() {
      if (desktopAuthOverlay) desktopAuthOverlay.style.display = 'none';
    };

    window.switchAuthTab = function(mode) {
      currentAuthMode = mode;
      if (authErrorMsg) authErrorMsg.style.display = 'none';
      if (otpErrorMsg) otpErrorMsg.style.display = 'none';
      
      // Ensure credentials view is visible and OTP view is hidden
      const credsView = document.getElementById('auth-credentials-view');
      const otpView = document.getElementById('auth-otp-view');
      if (credsView) credsView.style.display = 'block';
      if (otpView) otpView.style.display = 'none';

      // Step indicators
      const pill1 = document.getElementById('step-pill-1');
      const pill2 = document.getElementById('step-pill-2');
      if (pill1) pill1.classList.add('active');
      if (pill2) pill2.classList.remove('active');

      const title = document.getElementById('auth-card-title');
      const sub = document.getElementById('auth-card-sub');
      const btnText = document.getElementById('auth-btn-text');
      const rowDual = document.getElementById('row-dual-name');
      const footerPrompt = document.getElementById('auth-footer-prompt');
      const stepLabel1 = document.getElementById('step-label-1');

      if (mode === 'login') {
        if (title) title.textContent = "Sign In Account";
        if (sub) sub.textContent = "Enter your credentials to access your account.";
        if (btnText) btnText.textContent = "Log In";
        if (rowDual) rowDual.style.display = 'none';
        if (stepLabel1) stepLabel1.textContent = "Sign in to your account";
        if (footerPrompt) {
          footerPrompt.innerHTML = `Don't have an account? <a href="#" id="link-toggle-auth" onclick="switchAuthTab('register'); return false;">Sign up</a>`;
        }
      } else {
        if (title) title.textContent = "Sign Up Account";
        if (sub) sub.textContent = "Enter your personal data to create your account.";
        if (btnText) btnText.textContent = "Sign Up";
        if (rowDual) rowDual.style.display = 'grid';
        if (stepLabel1) stepLabel1.textContent = "Sign up your account";
        if (footerPrompt) {
          footerPrompt.innerHTML = `Already have an account? <a href="#" id="link-toggle-auth" onclick="switchAuthTab('login'); return false;">Log in</a>`;
        }
      }
    };

    window.togglePasswordVisibility = function(inputId, btnEl) {
      const pwdInput = document.getElementById(inputId);
      const icon = btnEl.querySelector('i');
      if (pwdInput.type === 'password') {
        pwdInput.type = 'text';
        icon.className = 'fa-solid fa-eye-slash';
      } else {
        pwdInput.type = 'password';
        icon.className = 'fa-solid fa-eye';
      }
    };

    // Update Account Profile UI card dynamically
    window.updateAccountProfileUI = function(user) {
      const nameEl = document.getElementById('account-user-name');
      const statusEl = document.getElementById('account-user-status');
      const uidEl = document.getElementById('account-user-uid');
      const actionArea = document.getElementById('account-action-area');
      const avatarIcon = document.getElementById('account-avatar-icon');

      if (user) {
        const emailStr = user.email || "Authenticated User";
        if (nameEl) nameEl.textContent = emailStr;
        if (statusEl) {
          statusEl.innerHTML = `<i class="fa-solid fa-circle-check" style="color: #10b981;"></i> Authenticated & Synchronized`;
          statusEl.style.color = "#10b981";
        }
        if (uidEl) {
          uidEl.textContent = `UID: ${user.uid}`;
          uidEl.style.display = 'block';
        }
        if (avatarIcon) avatarIcon.className = "fa-solid fa-user-astronaut";
        if (actionArea) {
          actionArea.innerHTML = `
            <button class="btn-outline" onclick="signOutUser()" style="border-color: rgba(239, 68, 68, 0.4); color: #f87171; background: rgba(239, 68, 68, 0.1); font-size: 13px; padding: 8px 16px; border-radius: 8px; cursor: pointer; display: flex; align-items: center; gap: 8px; transition: all 0.2s;">
              <i class="fa-solid fa-right-from-bracket"></i> Sign Out
            </button>
          `;
        }
      } else {
        if (nameEl) nameEl.textContent = "Guest User";
        if (statusEl) {
          statusEl.innerHTML = `<i class="fa-solid fa-circle-dot" style="font-size: 10px; color: #ef4444;"></i> Not signed in`;
          statusEl.style.color = "#a1a1aa";
        }
        if (uidEl) uidEl.style.display = 'none';
        if (actionArea) {
          actionArea.innerHTML = `
            <button class="btn-outline" onclick="showAuthOverlay()" style="border-color: rgba(0, 242, 254, 0.4); color: #00F2FE; background: rgba(0, 242, 254, 0.08); font-size: 13px; padding: 8px 16px; border-radius: 8px; cursor: pointer;">
              <i class="fa-solid fa-right-to-bracket"></i> Sign In / Register
            </button>
          `;
        }
      }
    };

    async function syncUserDataWithFirebase(user) {
      if (!user || typeof firebase === 'undefined') return;
      try {
        const dbRef = firebase.database().ref('users/' + user.uid + '/personal_data');
        const snapshot = await dbRef.once('value');
        let personalData = snapshot.val();

        if (!personalData) {
          personalData = {
            email: user.email,
            uid: user.uid,
            created_at: Date.now(),
            last_login: Date.now(),
            settings: {
              tts_enabled: true,
              tts_voice: "en-US-AriaNeural",
              tts_speed: "+20%",
              ai_tone: "Professional"
            },
            memory: {
              recent_commands: [],
              preferences: {}
            }
          };
          await dbRef.set(personalData);
        } else {
          await dbRef.update({ last_login: Date.now() });
        }

        let idToken = null;
        try {
          idToken = await user.getIdToken();
        } catch (e) {}
        personalData.idToken = idToken;

        localStorage.setItem('tilux_personal_data', JSON.stringify(personalData));
        const res = await fetch('http://127.0.0.1:8932/api/sync_user_personal', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(personalData)
        }).catch(e => null);

        if (res) {
          const syncData = await res.json().catch(e => null);
          if (syncData) {
            if (syncData.billing) {
              updateWalletModalUI(syncData.billing);
            }
            if (syncData.settings) {
              const s = syncData.settings;
              if (document.getElementById('tts-toggle')) document.getElementById('tts-toggle').checked = !!s.tts_enabled;
              if (document.getElementById('tts-voice') && s.tts_voice) document.getElementById('tts-voice').value = s.tts_voice;
              if (document.getElementById('ai-tone') && s.ai_tone) document.getElementById('ai-tone').value = s.ai_tone;
              if (document.getElementById('tts-speed') && s.tts_speed) {
                const speedInt = parseInt(String(s.tts_speed).replace('%', '').replace('+', ''));
                document.getElementById('tts-speed').value = speedInt;
                if (document.getElementById('speed-val-display')) {
                  document.getElementById('speed-val-display').innerText = (speedInt >= 0 ? '+' : '') + speedInt + '%';
                }
              }
            }
          }
        } else if (personalData.settings) {
          if (document.getElementById('tts-toggle')) document.getElementById('tts-toggle').checked = personalData.settings.tts_enabled;
          if (document.getElementById('tts-voice')) document.getElementById('tts-voice').value = personalData.settings.tts_voice || 'en-US-AriaNeural';
          if (document.getElementById('ai-tone')) document.getElementById('ai-tone').value = personalData.settings.ai_tone || 'Professional';
        }
      } catch (err) {
        
      }
    }

    window.signOutUser = async function() {
      try {
        if (typeof showToast === 'function') {
          showToast("Signing out and purging local session data...", "info");
        }

        if (window.currentUser && typeof firebase !== 'undefined') {
          try {
            const dbRef = firebase.database().ref('users/' + window.currentUser.uid + '/personal_data');
            await dbRef.update({ last_logout: Date.now() });
          } catch(e) {}
        }

        localStorage.clear();

        const res = await fetch('http://127.0.0.1:8932/api/clear_user_session', { method: 'POST' }).catch(e => null);
        if (res) {
          const cData = await res.json().catch(e => null);
          if (cData && cData.billing) {
            updateWalletModalUI(cData.billing);
          }
          if (cData && cData.settings) {
            if (document.getElementById('ai-tone')) document.getElementById('ai-tone').value = cData.settings.ai_tone || 'Professional';
            if (document.getElementById('tts-toggle')) document.getElementById('tts-toggle').checked = !!cData.settings.tts_enabled;
          }
        }

        if (typeof firebase !== 'undefined') {
          await firebase.auth().signOut();
        }

        window.currentUser = null;
        updateAccountProfileUI(null);
        if (inputField) {
          inputField.disabled = true;
          inputField.placeholder = "Authentication required: Please sign in...";
        }
        showAuthOverlay();

        if (typeof showToast === 'function') {
          showToast("Signed out successfully. All local credentials & user data erased.", "success");
        }
      } catch (err) {
        if (typeof showToast === 'function') {
          showToast("Error signing out: " + err.message, "error");
        }
      }
    };

    window.checkDesktopAuthSession = function() {
      const isOnline = navigator.onLine;
      const hasFirebase = typeof firebase !== 'undefined';
      const banner = document.getElementById('desktop-offline-banner');

      if (!isOnline || !hasFirebase) {
        showAuthOverlay();
        if (banner) banner.style.display = 'flex';
        if (inputField) {
          inputField.disabled = true;
          inputField.placeholder = "Authentication required: Connect to internet to sign in...";
        }
        return;
      }

      if (banner) banner.style.display = 'none';

      firebase.auth().onAuthStateChanged(async (user) => {
        window.currentUser = user;
        if (user) {
          localStorage.setItem('tilux_pc_user_email', user.email);
          hideAuthOverlay();
          if (inputField) {
            inputField.disabled = false;
            inputField.placeholder = "Ask Anything...";
          }
          updateAccountProfileUI(user);
          await syncUserDataWithFirebase(user);
          fetchBillingData();
        } else {
          localStorage.clear();
          updateAccountProfileUI(null);
          if (inputField) {
            inputField.disabled = true;
            inputField.placeholder = "Authentication required: Sign in to continue...";
          }
          showAuthOverlay();
        }
      });

      // Automatically refresh rotated Firebase ID tokens in the local backend
      let lastSyncedIdToken = null;
      firebase.auth().onIdTokenChanged(async (user) => {
        if (!user) {
          lastSyncedIdToken = null;
          return;
        }
        try {
          const freshToken = await user.getIdToken();
          if (freshToken && freshToken !== lastSyncedIdToken) {
            lastSyncedIdToken = freshToken;
            let cachedPersonal = {};
            try {
              cachedPersonal = JSON.parse(localStorage.getItem('tilux_personal_data') || '{}') || {};
            } catch (_) {}
            cachedPersonal.uid = user.uid;
            cachedPersonal.email = user.email;
            cachedPersonal.idToken = freshToken;
            localStorage.setItem('tilux_personal_data', JSON.stringify(cachedPersonal));
            fetch('http://127.0.0.1:8932/api/sync_user_personal', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(cachedPersonal)
            }).catch(() => {});
          }
        } catch (_) {}
      });
    };

    window.addEventListener('online', () => {
      const banner = document.getElementById('desktop-offline-banner');
      if (banner) banner.style.display = 'none';
      if (typeof firebase === 'undefined') {
        const scripts = [
          "https://www.gstatic.com/firebasejs/10.12.0/firebase-app-compat.js",
          "https://www.gstatic.com/firebasejs/10.12.0/firebase-auth-compat.js",
          "https://www.gstatic.com/firebasejs/10.12.0/firebase-database-compat.js"
        ];
        let loaded = 0;
        scripts.forEach(src => {
          const s = document.createElement('script');
          s.src = src;
          s.onload = () => {
            loaded++;
            if (loaded === scripts.length) {
              if (typeof initFirebase === 'function') initFirebase();
              checkDesktopAuthSession();
            }
          };
          document.head.appendChild(s);
        });
      } else {
        checkDesktopAuthSession();
      }
    });

    window.addEventListener('offline', () => {
      const banner = document.getElementById('desktop-offline-banner');
      if (banner) banner.style.display = 'flex';
      if (!window.currentUser) {
        showAuthOverlay();
        if (inputField) {
          inputField.disabled = true;
          inputField.placeholder = "Authentication required: No internet connection...";
        }
      }
    });

    // --- OTP TIMER & BOX CONTROLS ---
    function startOtpTimer(durationSeconds = 45) {
      if (otpCountdownInterval) clearInterval(otpCountdownInterval);
      let remaining = durationSeconds;
      const countEl = document.getElementById('otp-countdown');
      const timerText = document.getElementById('otp-timer-text');
      const resendLink = document.getElementById('otp-resend-link');
      if (timerText) timerText.style.display = '';
      if (resendLink) resendLink.style.display = 'none';
      if (countEl) countEl.textContent = remaining;

      otpCountdownInterval = setInterval(() => {
        remaining--;
        if (countEl) countEl.textContent = remaining;
        if (remaining <= 0) {
          clearInterval(otpCountdownInterval);
          if (timerText) timerText.style.display = 'none';
          if (resendLink) resendLink.style.display = '';
        }
      }, 1000);
    }

    window.onOtpInput = function(index, el, event) {
      // Handle paste of full 6-digit code into any box
      if (el.value.length > 1) {
        const digits = el.value.replace(/\D/g, '').slice(0, 6);
        for (let i = 0; i < 6; i++) {
          const box = document.getElementById(`otp-${i + 1}`);
          if (box) box.value = digits[i] || '';
        }
        const lastIndex = Math.min(digits.length, 6);
        const nextBox = document.getElementById(`otp-${lastIndex}`);
        if (nextBox) nextBox.focus();
        if (digits.length === 6) submitOtpVerification();
        return;
      }

      el.value = el.value.replace(/\D/g, '');
      if (el.value.length === 1 && index < 6) {
        const next = document.getElementById(`otp-${index + 1}`);
        if (next) next.focus();
      }

      // Auto-submit when all 6 digits are typed
      let allFilled = true;
      for (let i = 1; i <= 6; i++) {
        const b = document.getElementById(`otp-${i}`);
        if (!b || !b.value) { allFilled = false; break; }
      }
      if (allFilled) submitOtpVerification();
    };

    window.onOtpKeyDown = function(index, el, event) {
      if (event.key === 'Backspace' && !el.value && index > 1) {
        const prev = document.getElementById(`otp-${index - 1}`);
        if (prev) {
          prev.focus();
          prev.value = '';
        }
      }
    };

    window.backToCredentials = function() {
      if (otpCountdownInterval) clearInterval(otpCountdownInterval);
      const credsView = document.getElementById('auth-credentials-view');
      const otpView = document.getElementById('auth-otp-view');
      if (credsView) credsView.style.display = 'block';
      if (otpView) otpView.style.display = 'none';

      const pill1 = document.getElementById('step-pill-1');
      const pill2 = document.getElementById('step-pill-2');
      if (pill1) pill1.classList.add('active');
      if (pill2) pill2.classList.remove('active');
      if (authErrorMsg) authErrorMsg.style.display = 'none';
      if (otpErrorMsg) otpErrorMsg.style.display = 'none';
    };

    window.resendOtp = async function() {
      if (!pendingAuth.email) return;
      const resendLink = document.getElementById('otp-resend-link');
      if (resendLink) resendLink.textContent = "Sending...";
      try {
        let res = null;
        if (window.electronAPI && window.electronAPI.sendOtpEmail) {
          res = await window.electronAPI.sendOtpEmail(pendingAuth.email, pendingAuth.mode);
        } else {
          const fetchRes = await fetch('http://127.0.0.1:8932/api/auth/send_otp', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email: pendingAuth.email, purpose: pendingAuth.mode })
          });
          res = await fetchRes.json();
        }
        if (res && res.success) {
          if (res.isTestAccount && res.otp) {
            for (let i = 1; i <= 6; i++) {
              const b = document.getElementById(`otp-${i}`);
              if (b) b.value = res.otp[i - 1] || '';
            }
            if (typeof showToast === 'function') showToast(`[Dev Mode] New code ${res.otp} auto-filled`, "info");
          } else if (typeof showToast === 'function') {
            showToast("New verification code sent to your email!", "info");
          }
          startOtpTimer(45);
        } else {
          if (otpErrorText) otpErrorText.textContent = res.error || "Failed to resend code. Please try again.";
          if (otpErrorMsg) otpErrorMsg.style.display = 'flex';
        }
      } catch (err) {
        if (otpErrorText) otpErrorText.textContent = sanitizeFirebaseError(err);
        if (otpErrorMsg) otpErrorMsg.style.display = 'flex';
      } finally {
        if (resendLink) resendLink.textContent = "Resend Code";
      }
    };

    window.submitOtpVerification = async function() {
      if (otpErrorMsg) otpErrorMsg.style.display = 'none';
      let code = '';
      for (let i = 1; i <= 6; i++) {
        const box = document.getElementById(`otp-${i}`);
        code += box ? (box.value || '') : '';
      }

      if (code.length < 6) {
        if (otpErrorText) otpErrorText.textContent = "Please enter the complete 6-digit verification code.";
        if (otpErrorMsg) otpErrorMsg.style.display = 'flex';
        return;
      }

      const btn = document.getElementById('pc-btn-verify-otp');
      const btnText = document.getElementById('otp-btn-text');
      if (btn) btn.disabled = true;
      if (btnText) btnText.textContent = "Verifying...";

      try {
        let verifyRes = null;
        if (window.electronAPI && window.electronAPI.verifyOtp) {
          verifyRes = await window.electronAPI.verifyOtp(pendingAuth.email, code);
        } else {
          const vReq = await fetch('http://127.0.0.1:8932/api/auth/verify_otp', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email: pendingAuth.email, code: code })
          });
          verifyRes = await vReq.json();
        }

        if (!verifyRes || !verifyRes.valid) {
          if (otpErrorText) otpErrorText.textContent = verifyRes?.message || "Incorrect verification code. Please check your email and try again.";
          if (otpErrorMsg) otpErrorMsg.style.display = 'flex';
          return;
        }

        // OTP Validated! Complete Firebase Authentication
        if (pendingAuth.mode === 'register') {
          await firebase.auth().createUserWithEmailAndPassword(pendingAuth.email, pendingAuth.pass);
          if (pendingAuth.fname && window.socket) {
            window.socket.emit("save_owner_name", { first_name: pendingAuth.fname, last_name: pendingAuth.lname });
          }
          if (typeof showToast === 'function') showToast("Account created and email verified!", "success");
        } else {
          await firebase.auth().signInWithEmailAndPassword(pendingAuth.email, pendingAuth.pass);
          if (typeof showToast === 'function') showToast("Signed in successfully!", "success");
        }

        if (otpCountdownInterval) clearInterval(otpCountdownInterval);
        hideAuthOverlay();
      } catch (err) {
        if (otpErrorText) otpErrorText.textContent = sanitizeFirebaseError(err);
        if (otpErrorMsg) otpErrorMsg.style.display = 'flex';
      } finally {
        if (btn) btn.disabled = false;
        if (btnText) btnText.textContent = "Verify & Continue";
      }
    };

    window.submitAuthForm = async function() {
      const email = document.getElementById('pc-auth-email').value.trim();
      const pass = document.getElementById('pc-auth-password').value.trim();
      const btnSubmit = document.getElementById('pc-btn-submit');
      const btnText = document.getElementById('auth-btn-text');

      if (authErrorMsg) authErrorMsg.style.display = 'none';

      if (!email || !pass) {
        if (authErrorText) authErrorText.textContent = "Please enter both Email Address and Password.";
        if (authErrorMsg) authErrorMsg.style.display = 'flex';
        return;
      }

      if (pass.length < 6) {
        if (authErrorText) authErrorText.textContent = "Password must be at least 6 characters.";
        if (authErrorMsg) authErrorMsg.style.display = 'flex';
        return;
      }

      btnSubmit.disabled = true;
      btnText.textContent = "Sending Verification Code...";

      try {
        if (currentAuthMode === 'login') {
          // Pre-verify credentials with Firebase so incorrect passwords fail immediately before sending OTP
          await firebase.auth().signInWithEmailAndPassword(email, pass);
          await firebase.auth().signOut(); // Temporarily sign out until OTP confirmation
        }

        const fname = document.getElementById('pc-auth-fname') ? document.getElementById('pc-auth-fname').value.trim() : "";
        const lname = document.getElementById('pc-auth-lname') ? document.getElementById('pc-auth-lname').value.trim() : "";
        pendingAuth = { mode: currentAuthMode, fname, lname, email, pass };

        // Send OTP via Nodemailer & Save to Firebase
        let mailRes = null;
        if (window.electronAPI && window.electronAPI.sendOtpEmail) {
          mailRes = await window.electronAPI.sendOtpEmail(email, currentAuthMode);
        } else {
          const fetchRes = await fetch('http://127.0.0.1:8932/api/auth/send_otp', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email: email, purpose: currentAuthMode })
          });
          mailRes = await fetchRes.json();
        }

        if (mailRes && mailRes.success) {
          // Switch to OTP Verification View
          const credsView = document.getElementById('auth-credentials-view');
          const otpView = document.getElementById('auth-otp-view');
          if (credsView) credsView.style.display = 'none';
          if (otpView) otpView.style.display = 'block';

          const targetEmail = document.getElementById('otp-target-email');
          if (targetEmail) targetEmail.textContent = email;

          // Clear previous digit boxes
          for (let i = 1; i <= 6; i++) {
            const b = document.getElementById(`otp-${i}`);
            if (b) b.value = '';
          }
          const box1 = document.getElementById('otp-1');
          if (box1) box1.focus();

          // Step pill update: Step 2 active
          const pill1 = document.getElementById('step-pill-1');
          const pill2 = document.getElementById('step-pill-2');
          if (pill1) pill1.classList.remove('active');
          if (pill2) pill2.classList.add('active');

          startOtpTimer(45);
          if (mailRes.isTestAccount && mailRes.otp) {
            for (let i = 1; i <= 6; i++) {
              const b = document.getElementById(`otp-${i}`);
              if (b) b.value = mailRes.otp[i - 1] || '';
            }
            if (typeof showToast === 'function') {
              showToast(`[Dev Mode] Verification code ${mailRes.otp} auto-filled`, "info");
            }
          } else if (typeof showToast === 'function') {
            showToast(`Verification code sent to ${email}`, "info");
          }
        } else {
          if (authErrorText) authErrorText.textContent = mailRes?.error || "Failed to dispatch verification code. Please check your connection.";
          if (authErrorMsg) authErrorMsg.style.display = 'flex';
        }
      } catch (err) {
        if (authErrorText) authErrorText.textContent = sanitizeFirebaseError(err);
        if (authErrorMsg) authErrorMsg.style.display = 'flex';
      } finally {
        btnSubmit.disabled = false;
        btnText.textContent = currentAuthMode === 'login' ? "Log In" : "Sign Up";
      }
    };

    // Glitch Fix: Initialize Auth Tab explicitly to 'register' to guarantee 100% UI and JS sync
    switchAuthTab('register');

    // Initialize Auth Session Check on App Startup
    checkDesktopAuthSession();

    // --- DESKTOP SIDEBAR TAB & CHAT HISTORY MANAGER ---
    window.switchSidebarTab = function(tab) {
        const sysBtn = document.getElementById('tab-btn-system');
        const histBtn = document.getElementById('tab-btn-history');
        const sysPanel = document.getElementById('sidebar-system-panel');
        const histPanel = document.getElementById('sidebar-history-panel');

        if (tab === 'system') {
            if (sysBtn) sysBtn.classList.add('active');
            if (histBtn) histBtn.classList.remove('active');
            if (sysPanel) sysPanel.style.display = '';
            if (histPanel) histPanel.style.display = 'none';
        } else {
            if (histBtn) histBtn.classList.add('active');
            if (sysBtn) sysBtn.classList.remove('active');
            if (histPanel) histPanel.style.display = '';
            if (sysPanel) sysPanel.style.display = 'none';
            fetchDesktopHistory();
        }
    };

    window.fetchDesktopHistory = async function() {
        const container = document.getElementById('desktop-history-list');
        if (!container) return;
        try {
            const res = await fetch('http://127.0.0.1:8932/api/history');
            const sessions = await res.json();
            renderDesktopHistory(sessions);
        } catch(e) {
            container.innerHTML = '<div class="history-empty">Failed to load history</div>';
        }
    };

    function renderDesktopHistory(sessions) {
        const container = document.getElementById('desktop-history-list');
        if (!container) return;
        container.innerHTML = '';
        if (!sessions || sessions.length === 0) {
            container.innerHTML = '<div class="history-empty"><i class="fa-solid fa-comments"></i> No past conversations yet</div>';
            return;
        }
        sessions.forEach(s => {
            const item = document.createElement('div');
            item.className = `history-item${s.id === currentSessionId ? ' active' : ''}`;
            item.onclick = () => loadHistorySession(s.id);
            
            item.innerHTML = `
                <div class="history-info">
                    <span class="history-title"><i class="fa-solid fa-message" style="margin-right: 6px; font-size: 11px; color: var(--accent);"></i> ${escapeHtml(s.title || 'New Chat')}</span>
                    <span class="history-date">${escapeHtml(s.timestamp || '')}</span>
                </div>
                <button type="button" class="history-del-btn" title="Delete conversation" onclick="deleteHistorySession('${escapeHtml(s.id)}', event)">
                    <i class="fa-solid fa-trash"></i>
                </button>
            `;
            container.appendChild(item);
        });
    }

    window.loadHistorySession = async function(sessionId) {
        currentSessionId = sessionId;
        if (typeof window.renderPlanDialogue === 'function') {
            window.renderPlanDialogue([]);
        }
        try {
            const res = await fetch(`http://127.0.0.1:8932/api/history/${sessionId}`);
            const session = await res.json();
            if (session && session.messages) {
                isFirstMessage = false;
                if (initialView) {
                    initialView.classList.add('fade-out');
                    initialView.style.display = 'none';
                }
                if (chatHistory) {
                    revokeBlobList(_activeChatBlobUrls);
                    chatHistory.classList.remove('hidden');
                    chatHistory.innerHTML = '';
                }
                if (orbContainer) {
                    orbContainer.classList.add('docked');
                    if (initialView && initialView.contains(orbContainer)) {
                        document.body.appendChild(orbContainer);
                    }
                }
                session.messages.forEach((msg, idx) => {
                    if (msg.sender === 'User') {
                        let attHtml = null;
                        if (msg.attachments && msg.attachments.length > 0) {
                            let imgHtml = msg.attachments.map(url => `<img src="http://127.0.0.1:8932${encodeURI(url)}" class="chat-attachment-img">`).join('');
                            attHtml = `<div class="chat-attachment-container">${imgHtml}</div>`;
                        }
                        addMessage('User', msg.text || '', attHtml, null, msg.text || '', idx);
                    } else {
                        addMessage('AI', formatMarkdownAndProxyImages(msg.text), null, msg.worked_for, null, idx);
                        // Wrap generated images in the just-added message
                        const lastMsg = chatHistory.lastElementChild;
                        if (lastMsg) wrapGeneratedImages(lastMsg.querySelector('.msg-content'));
                    }
                });
                if (chatHistory) chatHistory.scrollTop = chatHistory.scrollHeight;
                fetchDesktopHistory();
            }
        } catch(e) {
            
        }
    };

    window.startNewChat = async function() {
        currentSessionId = null;
        isFirstMessage = true;
        if (typeof window.renderPlanDialogue === 'function') {
            window.renderPlanDialogue([]);
        }
        try {
            await fetch('http://127.0.0.1:8932/api/history/new', { method: 'POST' });
        } catch(e) {}
        if (chatHistory) {
            revokeBlobList(_activeChatBlobUrls);
            chatHistory.innerHTML = '';
            chatHistory.classList.add('hidden');
        }
        if (initialView) {
            initialView.classList.remove('hidden');
            initialView.classList.remove('fade-out');
            initialView.style.display = '';
        }
        if (orbContainer) {
            orbContainer.classList.remove('docked');
            if (initialView && !initialView.contains(orbContainer)) {
                initialView.insertBefore(orbContainer, initialView.firstChild);
            }
        }
        fetchDesktopHistory();
    };

    window.deleteHistorySession = async function(sessionId, event) {
        if (event) event.stopPropagation();
        try {
            await fetch(`http://127.0.0.1:8932/api/history/${sessionId}`, { method: 'DELETE' });
            fetchDesktopHistory();
        } catch(e) {}
    };

    // Load desktop history on app start
    fetchDesktopHistory();
});

let currentSessionId = null;

// Image Preview Logic
window.openImagePreview = function(src) {
    const modal = document.getElementById('imagePreviewModal');
    const img = document.getElementById('imagePreviewImg');
    if (modal && img) {
        img.src = src;
        modal.classList.remove('hidden');
    }
};

window.closeImagePreview = function(e) {
    if (e && e.stopPropagation) e.stopPropagation();
    const modal = document.getElementById('imagePreviewModal');
    if (modal) {
        modal.classList.add('hidden');
    }
};

window.savePreviewImage = function(e) {
    if (e && e.stopPropagation) e.stopPropagation();
    const img = document.getElementById('imagePreviewImg');
    if (img && img.src) {
        const a = document.createElement('a');
        a.href = img.src;
        a.download = `tilux-image-${Date.now()}.jpg`;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
    }
};

// Delegate clicks on chat images to open the preview
document.getElementById('chat-history').addEventListener('click', function(e) {
    if (e.target && e.target.tagName === 'IMG' && !e.target.closest('.user-icon') && !e.target.closest('.ai-icon')) {
        window.openImagePreview(e.target.src);
    }
});

// Disable right-click context menu (prevents browser inspect element)
document.addEventListener('contextmenu', function(e) {
    const target = e.target;
    if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)) {
        return; // Allow native copy/paste inside input fields
    }
    e.preventDefault();
});

// Suppress DevTools shortcuts inside the renderer window
document.addEventListener('keydown', function(e) {
    const key = (e.key || '').toLowerCase();
    if (
        key === 'f12' ||
        (e.ctrlKey && e.shiftKey && (key === 'i' || key === 'j' || key === 'c')) ||
        (e.metaKey && e.altKey && (key === 'i' || key === 'j' || key === 'c')) ||
        (e.ctrlKey && key === 'u')
    ) {
        e.preventDefault();
        e.stopPropagation();
    }
});

// --- CROSS-PLATFORM RESTART SERVER & MAIN APP ---
window.restartServerAndApp = async function() {
    const confirmed = await window.showTiluxConfirm("Restart both the Tilux server and the desktop application?", "Restart Tilux");
    if (!confirmed) return;

    showToast("Initiating complete server & app restart...", "info");

    if (window.electronAPI && typeof window.electronAPI.restartAppAndServer === 'function') {
        window.electronAPI.restartAppAndServer();
        return;
    }

    try {
        await fetch('http://127.0.0.1:8932/api/restart_server', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ restart_app: true })
        });
    } catch(e) {}

    showToast("Rebooting server & app... Reconnecting in 3s", "warning");

    let attempts = 0;
    const pollInterval = setInterval(async () => {
        attempts++;
        try {
            const res = await fetch('http://127.0.0.1:8932/api/host_info', { cache: 'no-store' });
            if (res.ok) {
                clearInterval(pollInterval);
                showToast("Server reconnected successfully!", "success");
                setTimeout(() => window.location.reload(), 600);
            }
        } catch(e) {}
        if (attempts > 30) {
            clearInterval(pollInterval);
            showToast("Server restart taking longer than expected. Please refresh page.", "error");
        }
    }, 800);
};

window.showBackendBootFailure = function(info) {
    if (!info) return;
    const existing = document.getElementById('boot-failure-panel');
    if (existing) existing.remove();

    const panel = document.createElement('div');
    panel.id = 'boot-failure-panel';
    panel.setAttribute('role', 'alert');
    panel.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:99999;padding:14px 18px;background:#1f0a0c;border-bottom:2px solid #ef4444;color:#fecaca;font-family:inherit;font-size:13px;line-height:1.5;box-shadow:0 10px 30px rgba(0,0,0,0.5);max-height:52vh;overflow:auto;';

    const title = document.createElement('div');
    title.textContent = 'The local engine did not start, so the chat cannot answer yet';
    title.style.cssText = 'font-weight:700;font-size:14px;color:#fff;margin-bottom:6px;';
    panel.appendChild(title);

    const list = document.createElement('ul');
    list.style.cssText = 'margin:0 0 10px 18px;padding:0;list-style:disc;';
    (info.hints || []).forEach((hint) => {
        const li = document.createElement('li');
        li.textContent = hint;
        list.appendChild(li);
    });
    panel.appendChild(list);

    if (info.logTail) {
        const details = document.createElement('details');
        details.style.cssText = 'margin-bottom:10px;';
        const summary = document.createElement('summary');
        summary.textContent = 'Show engine startup log';
        summary.style.cssText = 'cursor:pointer;color:#fca5a5;user-select:none;';
        const pre = document.createElement('pre');
        pre.textContent = info.logTail;
        pre.style.cssText = 'margin:8px 0 0;padding:10px;background:#0b0507;border:1px solid #7f1d1d;border-radius:8px;font-size:11px;line-height:1.45;white-space:pre-wrap;word-break:break-word;color:#f8d7da;max-height:220px;overflow:auto;';
        details.appendChild(summary);
        details.appendChild(pre);
        panel.appendChild(details);
    }

    const row = document.createElement('div');
    row.style.cssText = 'display:flex;gap:8px;flex-wrap:wrap;';

    const copyBtn = document.createElement('button');
    copyBtn.textContent = 'Copy details';
    copyBtn.style.cssText = 'padding:6px 12px;border-radius:8px;border:1px solid #ef4444;background:transparent;color:#fecaca;cursor:pointer;font-size:12px;';
    copyBtn.onclick = async () => {
        const text = [...(info.hints || []), '', info.logTail || '', info.reportPath ? `Report file: ${info.reportPath}` : ''].join('\n');
        try {
            await navigator.clipboard.writeText(text);
            copyBtn.textContent = 'Copied';
        } catch (_) {
            copyBtn.textContent = 'Copy failed';
        }
        setTimeout(() => { copyBtn.textContent = 'Copy details'; }, 1800);
    };

    const retryBtn = document.createElement('button');
    retryBtn.textContent = 'Restart engine';
    retryBtn.style.cssText = 'padding:6px 12px;border-radius:8px;border:none;background:#ef4444;color:#fff;cursor:pointer;font-size:12px;font-weight:600;';
    retryBtn.onclick = () => {
        if (window.electronAPI && window.electronAPI.restartAppAndServer) {
            window.electronAPI.restartAppAndServer();
        } else {
            window.location.reload();
        }
    };

    const closeBtn = document.createElement('button');
    closeBtn.textContent = 'Dismiss';
    closeBtn.style.cssText = 'padding:6px 12px;border-radius:8px;border:1px solid rgba(255,255,255,0.25);background:transparent;color:#fecaca;cursor:pointer;font-size:12px;';
    closeBtn.onclick = () => panel.remove();

    row.appendChild(retryBtn);
    row.appendChild(copyBtn);
    row.appendChild(closeBtn);
    panel.appendChild(row);

    document.body.appendChild(panel);
};

(function watchBackendBoot() {
    if (!window.electronAPI) return;
    const show = (info) => { if (info) window.showBackendBootFailure(info); };
    if (typeof window.electronAPI.onBackendBootFailure === 'function') {
        window.electronAPI.onBackendBootFailure(show);
    }
    if (typeof window.electronAPI.getBootFailure === 'function') {
        window.electronAPI.getBootFailure().then(show).catch(() => {});
    }
})();


