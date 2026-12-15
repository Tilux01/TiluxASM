let selectedFiles = [];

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
        previewContainer.innerHTML = '';
        selectedFiles.forEach((file, index) => {
            const item = document.createElement('div');
            item.className = 'attachment-preview-item';
            
            if (file.type.startsWith('image/')) {
                const img = document.createElement('img');
                img.src = URL.createObjectURL(file);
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
        const cleanText = text.replace(/[*_~`]/g, '').slice(0, 150) + (text.length > 150 ? '...' : '');
        if (window.electronAPI && window.electronAPI.showNotification) {
            window.electronAPI.showNotification(cleanText);
        }
    }

    function addMessage(sender, text, workedFor = null, rawPrompt = null) {
        const msgDiv = document.createElement('div');
        msgDiv.className = `message ${sender.toLowerCase()}`;
        
        const contentDiv = document.createElement('div');
        contentDiv.className = 'msg-content';
        contentDiv.innerHTML = text;

        if (workedFor && sender.toLowerCase() === 'ai') {
            const workedDiv = document.createElement('div');
            workedDiv.className = 'worked-for-container';
            workedDiv.innerHTML = `<span class="worked-for-badge"><i class="fa-solid fa-clock"></i> Worked for ${workedFor}</span>`;
            contentDiv.appendChild(workedDiv);
        }

        if (sender.toLowerCase() === 'user') {
            msgDiv.dataset.rawPrompt = rawPrompt || text;

            const wrapper = document.createElement('div');
            wrapper.className = 'user-msg-wrapper';

            const actionsDiv = document.createElement('div');
            actionsDiv.className = 'user-msg-actions';

            const editBtn = document.createElement('button');
            editBtn.className = 'msg-action-btn edit-prompt-btn';
            editBtn.title = 'Edit prompt';
            editBtn.innerHTML = '<i class="fa-solid fa-pen"></i>';
            editBtn.onclick = (e) => {
                e.stopPropagation();
                openPromptEditor(msgDiv);
            };

            const copyBtn = document.createElement('button');
            copyBtn.className = 'msg-action-btn copy-prompt-btn';
            copyBtn.title = 'Copy prompt';
            copyBtn.innerHTML = '<i class="fa-regular fa-copy"></i>';
            copyBtn.onclick = (e) => {
                e.stopPropagation();
                navigator.clipboard.writeText(msgDiv.dataset.rawPrompt || contentDiv.innerText);
                copyBtn.innerHTML = '<i class="fa-solid fa-check"></i>';
                setTimeout(() => copyBtn.innerHTML = '<i class="fa-regular fa-copy"></i>', 2000);
            };

            actionsDiv.appendChild(editBtn);
            actionsDiv.appendChild(copyBtn);

            wrapper.appendChild(contentDiv);
            wrapper.appendChild(actionsDiv);
            msgDiv.appendChild(wrapper);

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
                wrapper.style.display = 'flex';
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
        } else {
            msgDiv.appendChild(contentDiv);
        }

        chatHistory.appendChild(msgDiv);
        chatHistory.scrollTop = chatHistory.scrollHeight;
    }

    function openPromptEditor(msgDiv) {
        if (isProcessingText) return;
        const wrapper = msgDiv.querySelector('.user-msg-wrapper');
        const editBox = msgDiv.querySelector('.msg-edit-box');
        if (!wrapper || !editBox) return;
        const textarea = editBox.querySelector('.msg-edit-textarea');

        document.querySelectorAll('.msg-edit-box').forEach(box => {
            if (box !== editBox && box.style.display !== 'none') {
                box.style.display = 'none';
                const parentWrap = box.parentElement.querySelector('.user-msg-wrapper');
                if (parentWrap) parentWrap.style.display = 'flex';
            }
        });

        textarea.value = msgDiv.dataset.rawPrompt || '';
        wrapper.style.display = 'none';
        editBox.style.display = 'flex';
        textarea.style.height = 'auto';
        textarea.style.height = Math.min(textarea.scrollHeight + 5, 200) + 'px';
        textarea.focus();
    }

    async function triggerPromptEdit(msgDiv, newPrompt) {
        if (isProcessingText) return;
        const allMsgs = Array.from(chatHistory.querySelectorAll('.message'));
        const editIndex = allMsgs.indexOf(msgDiv);
        if (editIndex === -1) return;

        let current = msgDiv;
        while (current) {
            const next = current.nextElementSibling;
            current.remove();
            current = next;
        }

        await executePrompt(newPrompt, editIndex, []);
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

    function createAiMessage(loadingId) {
        const msgDiv = document.createElement('div');
        msgDiv.className = 'message ai';
        msgDiv.id = `msg-${loadingId}`;
        
        const contentDiv = document.createElement('div');
        contentDiv.className = 'msg-content';
        
        contentDiv.innerHTML = `<div id="events-container-${loadingId}" class="events-container"></div><div id="text-response-${loadingId}"></div><div id="worked-for-${loadingId}" class="worked-for-container" style="display: none;"></div>`;
        
        msgDiv.appendChild(contentDiv);
        chatHistory.appendChild(msgDiv);
        chatHistory.scrollTop = chatHistory.scrollHeight;
        
        return {
            updateEvents: function(events) {
                const container = document.getElementById(`events-container-${loadingId}`);
                if (!container || !events || events.length === 0) return;
                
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

                    if (ev.status === "running") {
                        if (el.dataset.status !== "running") {
                            el.dataset.status = "running";
                            const contentStr = String(ev.content || '').trim();
                            const isSubagent = /delegate_codebase_scan|review_and_verify/.test(contentStr);
                            if (isSubagent) el.dataset.subagent = "true";
                            let label = ev.type === "think" ? "Thinking..." : (isSubagent ? "Subagent exploring the codebase..." : "Running a command...");
                            const kidsCount = Array.isArray(ev.children) ? ev.children.length : 0;
                            if (kidsCount) {
                                el.innerHTML = `<details class="ai-steps-details"${isOpen ? ' open' : ''}><summary class="ai-steps-summary"><i class="fa-solid fa-circle-notch fa-spin" style="color: #a855f7;"></i> ${label}</summary></details>`;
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
                            const isSubagent = ev.type !== "think" && /delegate_codebase_scan|review_and_verify/.test(contentStr);
                            if (isSubagent) el.dataset.subagent = "true";
                            let label = ev.type === "think" ? `Thought${durStr}` : (isSubagent ? `Subagent explored the codebase${durStr}` : `Ran a command${durStr}`);
                            let rawEvContent = ev.content || "";
                            if (ev.type === "think" && /\b(?:rule|rules|instruction|prompt|guardrail|policy|cannot\s+reveal|not\s+reveal|share\s+information)\b/i.test(rawEvContent)) {
                                rawEvContent = "Analyzed query and planned execution.";
                            }
                            let content = rawEvContent ? (typeof marked !== 'undefined' ? String(marked.parse(String(rawEvContent).trim())).trim().replace(/(<p>\s*(<br\s*\/?>)?\s*<\/p>|<br\s*\/?>|\s)+$/gi, '').trim() : rawEvContent.replace(/</g, "&lt;").replace(/>/g, "&gt;")) : "Finished thinking.";
                            el.innerHTML = `<details class="ai-steps-details"${isOpen ? ' open' : ''}><summary class="ai-steps-summary"><i class="fa-solid fa-chevron-right arrow-icon"></i> ${label}</summary><div class="ai-step"><i class="fa-solid fa-code-commit" style="margin-top: 4px;"></i> <div class="ai-step-content">${content}</div></div></details>`;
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
                    chatHistory.scrollTop = chatHistory.scrollHeight;
                }
            },
            setReply: function(text, workedFor) {
                const container = document.getElementById(`events-container-${loadingId}`);
                if (container) {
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
                }
                const textResponse = document.getElementById(`text-response-${loadingId}`);
                if (textResponse) {
                    textResponse.innerHTML = typeof marked !== 'undefined' ? marked.parse(text) : text;
                }
                const workedContainer = document.getElementById(`worked-for-${loadingId}`);
                if (workedContainer && workedFor) {
                    workedContainer.innerHTML = `<span class="worked-for-badge"><i class="fa-solid fa-clock"></i> Worked for ${workedFor}</span>`;
                    workedContainer.style.display = 'block';
                }
                chatHistory.scrollTop = chatHistory.scrollHeight;
            },
            setError: function(text) {
                const textResponse = document.getElementById(`text-response-${loadingId}`);
                if (textResponse) {
                    textResponse.innerHTML = typeof marked !== 'undefined' ? marked.parse(text) : text;
                }
            }
        };
    }

    let isProcessingText = false;
    let currentAbortController = null;
    let statusInterval = null;

    async function stopGeneration() {
        if (!isProcessingText) return;
        
        // Abort the fetch request
        if (currentAbortController) {
            currentAbortController.abort();
            currentAbortController = null;
        }
        
        // Tell the backend to stop
        try {
            await fetch('http://127.0.0.1:8932/api/stop', { method: 'POST' });
        } catch(e) {}
        
        // Reset UI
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

    async function sendText(isVoice = false) {
        if (isProcessingText) return;
        const text = inputField.value.trim();
        if (!text && selectedFiles.length === 0) return;

        const filesToSend = [...selectedFiles];
        selectedFiles = [];
        if (document.getElementById('attachment-preview-container')) {
            document.getElementById('attachment-preview-container').innerHTML = '';
        }
        inputField.value = '';

        await executePrompt(text, null, filesToSend);
    }

    async function executePrompt(text, editIndex = null, files = []) {
        isProcessingText = true;
        
        const sendIcon = document.getElementById('send-icon');
        if (sendIcon) {
            sendIcon.className = 'fa-solid fa-stop';
            sendIcon.style.color = '#ef4444';
        }

        transitionToChat();
        
        let attachmentHtml = '';
        files.forEach(file => {
            if (file.type.startsWith('image/')) {
                attachmentHtml += `<img src="${URL.createObjectURL(file)}" style="max-width: 400px; max-height: 300px; object-fit: contain; border-radius: 8px; margin-top: 10px; display: block;">`;
            } else {
                attachmentHtml += `<div style="background: rgba(255,255,255,0.1); padding: 8px; border-radius: 6px; margin-top: 10px; font-size: 12px;"><i class="fa-solid fa-file-lines"></i> ${file.name}</div>`;
            }
        });
        
        const finalMessageHtml = text + (attachmentHtml ? `<div style="display: flex; gap: 10px; flex-wrap: wrap;">${attachmentHtml}</div>` : '');
        addMessage('User', finalMessageHtml, null, text);
        
        const loadingId = Date.now();
        const aiMessage = createAiMessage(loadingId);

        let pollStatus = true;
        statusInterval = setInterval(async () => {
            if (!pollStatus) {
                if (statusInterval) clearInterval(statusInterval);
                return;
            }
            try {
                const res = await fetch('http://127.0.0.1:8932/api/status');
                const data = await res.json();
                if (data.events) {
                    aiMessage.updateEvents(data.events);
                }
            } catch (e) {
                // ignore
            }
        }, 500);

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
            files.forEach(file => {
                formData.append('attachments', file);
            });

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
            
            if (data.events) {
                aiMessage.updateEvents(data.events);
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
                aiMessage.setError("Error connecting to backend.");
            }
        } finally {
            pollStatus = false;
            if (statusInterval) {
                clearInterval(statusInterval);
                statusInterval = null;
            }
            
            isProcessingText = false;
            inputField.disabled = false;
            
            const sendIcon = document.getElementById('send-icon');
            if (sendIcon) {
                sendIcon.className = 'fa-solid fa-arrow-up';
                sendIcon.style.color = '';
            }
            
            inputField.focus();
        }
    }

    let mediaRecorder = null;
    let audioChunks = [];

    async function startVoice() {
        if (isRecording) {
            if (mediaRecorder && mediaRecorder.state !== "inactive") {
                mediaRecorder.stop();
            }
            return;
        }
        
        isRecording = true;
        micBtn.classList.add('recording');
        micBtn.innerHTML = '<i class="fa-solid fa-stop"></i>';
        inputField.placeholder = "Listening... (Press Stop to send)";
        inputField.disabled = true;

        try {
            const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            mediaRecorder = new MediaRecorder(stream);
            audioChunks = [];
            
            mediaRecorder.ondataavailable = event => {
                if (event.data.size > 0) {
                    audioChunks.push(event.data);
                }
            };
            
            mediaRecorder.onstop = async () => {
                stream.getTracks().forEach(track => track.stop());
                
                isRecording = false;
                micBtn.classList.remove('recording');
                micBtn.innerHTML = '<i class="fa-solid fa-microphone"></i>';
                inputField.placeholder = "Processing voice...";
                
                const loadingId = Date.now();
                let aiMessage = createAiMessage(loadingId);
                
                const userMsgPlaceholder = document.createElement('div');
                chatHistory.appendChild(userMsgPlaceholder);
                
                let pollStatus = true;
                let statusInterval = setInterval(async () => {
                    if (!pollStatus) {
                        clearInterval(statusInterval);
                        return;
                    }
                    try {
                        const res = await fetch('http://127.0.0.1:8932/api/status');
                        const data = await res.json();
                        if (data.events && aiMessage) {
                            aiMessage.updateEvents(data.events);
                        }
                    } catch (e) {}
                }, 500);

                const audioBlob = new Blob(audioChunks, { type: 'audio/webm' });
                const formData = new FormData();
                formData.append("audio", audioBlob, "voice.webm");
                
                try {
                    const response = await fetch('http://127.0.0.1:8932/api/voice_upload', {
                        method: 'POST',
                        body: formData
                    });
                    const data = await response.json();
                    
                    pollStatus = false;
                    clearInterval(statusInterval);
                    transitionToChat();
                    
                    if (data.text) {
                        userMsgPlaceholder.className = 'message user';
                        userMsgPlaceholder.innerHTML = `<div class="msg-content">${data.text}</div>`;
                        
                        // Pass text to backend to chat
                        const chatRes = await fetch('http://127.0.0.1:8932/api/chat', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ message: data.text })
                        });
                        const chatData = await chatRes.json();
                        
                        if (chatData.events) {
                            aiMessage.updateEvents(chatData.events);
                        }
                        aiMessage.setReply(chatData.reply || chatData.error);
                        if (chatData.reply) sendDesktopNotification(chatData.reply);
                    } else {
                        userMsgPlaceholder.remove();
                        aiMessage.setError(data.error || "Did not catch that. Please try again.");
                    }
                } catch (e) {
                    pollStatus = false;
                    clearInterval(statusInterval);
                    userMsgPlaceholder.remove();
                    aiMessage.setError("Voice upload failed.");
                }
                
                inputField.placeholder = "Ask Anything...";
                inputField.disabled = false;
                inputField.focus();
            };
            
            mediaRecorder.start();
        } catch (e) {
            isRecording = false;
            micBtn.classList.remove('recording');
            micBtn.innerHTML = '<i class="fa-solid fa-microphone"></i>';
            inputField.placeholder = "Ask Anything...";
            inputField.disabled = false;
            showToast("Microphone access denied.", "error");
        }
    }

    // New Functionalities
    window.clearChat = function() {
        chatHistory.innerHTML = "";
        addMessage('AI', 'Memory cleared. How can I assist you now?');
        showToast("Memory cleared successfully", "success");
    };

    window.killAudio = async function() {
        await fetch('http://127.0.0.1:8932/api/kill_audio', { method: 'POST' });
        showToast("Audio playback stopped", "success");
        
    };

    window.showToast = function(message, type = "info") {
        const container = document.getElementById('toast-container');
        if (!container) return;
        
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

        try {
            fetch('/api/trigger', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action: action })
            }).catch(() => {});
        } catch(e) {}

        if (inputField) {
            inputField.value = promptText;
            if (typeof sendText === 'function') {
                await sendText(false);
            }
        }
    };

    async function fetchSystemStats() {
        try {
            const res = await fetch('http://127.0.0.1:8932/api/system');
            const data = await res.json();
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
            
        }
    }

    // --- Settings Logic ---
    let settingsOpen = false;

    window.toggleSettings = function() {
        const chatContainer = document.querySelector('.chat-container');
        const settingsView = document.getElementById('settings-view');
        
        settingsOpen = !settingsOpen;
        if (settingsOpen) {
            chatContainer.style.display = 'none';
            settingsView.style.display = 'block';
            loadSettings();
        } else {
            settingsView.style.display = 'none';
            chatContainer.style.display = 'flex';
        }
    };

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
                if (document.getElementById('remote-token-val')) document.getElementById('remote-token-val').innerText = data.token;
            }
        } catch(e) {
            
        }
    };

    window.regeneratePairToken = async function() {
        try {
            const res = await fetch('http://127.0.0.1:8932/api/regenerate_pair_token', { method: 'POST' });
            const data = await res.json();
            if (data.status === 'success') {
                await fetchQrPair();
                alert('New Pair Token generated: ' + data.pair_token);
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
            document.getElementById('tts-voice').value = data.tts_voice || 'en-US-AriaNeural';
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
        } catch(e) {
            
        }
    };

    // Start background fetching
    setInterval(fetchSystemStats, 3000); // Update stats every 3s
    fetchSystemStats(); // Initial fetch

    // Event Listeners
    sendBtn.addEventListener('click', () => {
        if (isProcessingText) stopGeneration();
        else sendText();
    });
    inputField.addEventListener('keypress', (e) => {
        if (e.key === 'Enter' && !isProcessingText) sendText();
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
                    <span class="history-title"><i class="fa-solid fa-message" style="margin-right: 6px; font-size: 11px; color: var(--accent);"></i> ${s.title}</span>
                    <span class="history-date">${s.timestamp}</span>
                </div>
                <button type="button" class="history-del-btn" title="Delete conversation" onclick="deleteHistorySession('${s.id}', event)">
                    <i class="fa-solid fa-trash"></i>
                </button>
            `;
            container.appendChild(item);
        });
    }

    window.loadHistorySession = async function(sessionId) {
        currentSessionId = sessionId;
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
                    chatHistory.classList.remove('hidden');
                    chatHistory.innerHTML = '';
                }
                if (orbContainer) {
                    orbContainer.classList.add('docked');
                    if (initialView && initialView.contains(orbContainer)) {
                        document.body.appendChild(orbContainer);
                    }
                }
                session.messages.forEach(msg => {
                    if (msg.sender === 'User') {
                        addMessage('User', msg.text, null, msg.text);
                    } else {
                        addMessage('AI', formatMarkdownAndProxyImages(msg.text), msg.worked_for);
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
        try {
            await fetch('http://127.0.0.1:8932/api/history/new', { method: 'POST' });
        } catch(e) {}
        if (chatHistory) {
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

let currentAuthMode = 'register';

window.showAuthOverlay = function() {
    const overlay = document.getElementById('desktop-auth-overlay');
    if (overlay) overlay.style.display = 'flex';
};

window.hideAuthOverlay = function() {
    const overlay = document.getElementById('desktop-auth-overlay');
    if (overlay) overlay.style.display = 'none';
};

window.switchAuthTab = function(mode) {
    currentAuthMode = mode;
    const authErrorMsg = document.getElementById('auth-error-msg');
    if (authErrorMsg) authErrorMsg.style.display = 'none';
    
    const title = document.getElementById('auth-card-title');
    const sub = document.getElementById('auth-card-sub');
    const btnText = document.getElementById('auth-btn-text');
    const rowDual = document.getElementById('row-dual-name');
    const footerPrompt = document.getElementById('auth-footer-prompt');
    const stepLabel = document.getElementById('step-label-1');

    if (mode === 'login') {
        if (title) title.textContent = "Sign In Account";
        if (sub) sub.textContent = "Enter your credentials to access your account.";
        if (btnText) btnText.textContent = "Log In";
        if (rowDual) rowDual.style.display = 'none';
        if (stepLabel) stepLabel.textContent = "Sign in to your account";
        if (footerPrompt) {
            footerPrompt.innerHTML = `Don't have an account? <a href="#" id="link-toggle-auth" onclick="switchAuthTab('register'); return false;">Sign up</a>`;
        }
    } else {
        if (title) title.textContent = "Sign Up Account";
        if (sub) sub.textContent = "Enter your personal data to create your account.";
        if (btnText) btnText.textContent = "Sign Up";
        if (rowDual) rowDual.style.display = 'grid';
        if (stepLabel) stepLabel.textContent = "Sign up your account";
        if (footerPrompt) {
            footerPrompt.innerHTML = `Already have an account? <a href="#" id="link-toggle-auth" onclick="switchAuthTab('login'); return false;">Log in</a>`;
        }
    }
};

window.togglePasswordVisibility = function(inputId, btnEl) {
    const pwdInput = document.getElementById(inputId);
    if (!pwdInput) return;
    const icon = btnEl.querySelector('i');
    if (pwdInput.type === 'password') {
        pwdInput.type = 'text';
        if (icon) icon.className = 'fa-solid fa-eye-slash';
    } else {
        pwdInput.type = 'password';
        if (icon) icon.className = 'fa-solid fa-eye';
    }
};

window.submitAuthForm = function() {
    const email = document.getElementById('pc-auth-email')?.value.trim();
    const password = document.getElementById('pc-auth-password')?.value;
    const errText = document.getElementById('auth-error-text');
    const errBox = document.getElementById('auth-error-msg');

    if (!email || !password) {
        if (errText) errText.textContent = "Please fill in all required fields.";
        if (errBox) errBox.style.display = 'flex';
        return;
    }

    if (typeof firebase !== 'undefined' && firebase.auth) {
        if (currentAuthMode === 'register') {
            firebase.auth().createUserWithEmailAndPassword(email, password)
                .then(() => window.hideAuthOverlay())
                .catch((err) => {
                    if (errText) errText.textContent = err.message;
                    if (errBox) errBox.style.display = 'flex';
                });
        } else {
            firebase.auth().signInWithEmailAndPassword(email, password)
                .then(() => window.hideAuthOverlay())
                .catch((err) => {
                    if (errText) errText.textContent = err.message;
                    if (errBox) errBox.style.display = 'flex';
                });
        }
    } else {
        if (errText) errText.textContent = "Authentication service unavailable. Please check your connection and try again.";
        if (errBox) errBox.style.display = 'flex';
    }
};

// Disable right-click context menu (prevents browser inspect element)
document.addEventListener('contextmenu', function(e) {
    const target = e.target;
    if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)) {
        return;
    }
    e.preventDefault();
});

// Suppress DevTools shortcuts inside the browser view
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
    if (!confirm("Restart both the Tilux server and the desktop application?")) return;

    showToast("Initiating complete server & app restart...", "info");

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


