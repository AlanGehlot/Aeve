
        // =============================================
        //  STATE
        // =============================================
        let currentTab = 'chat';
        let isCollapsed = false;
        let currentProjectId = null;
        let activeConversationId = null;
        let openTabs = []; // {path, name, language}
        let activeTabPath = null;
        let isSending = false;
        let pollingInterval = null;

        // =============================================
        //  TOAST NOTIFICATION SYSTEM
        // =============================================
        function showToast(message, type = 'success') {
            const container = document.getElementById('toast-container');
            const toast = document.createElement('div');
            toast.className = 'toast ' + type;
            toast.textContent = message;
            container.appendChild(toast);
            setTimeout(() => {
                toast.classList.add('removing');
                setTimeout(() => toast.remove(), 300);
            }, 3500);
        }

        // =============================================
        //  XSS PROTECTION
        // =============================================
        function escapeHtml(str) {
            const div = document.createElement('div');
            div.appendChild(document.createTextNode(str));
            return div.innerHTML;
        }

        // =============================================
        //  BASIC MARKDOWN RENDERER
        // =============================================
        function renderMarkdown(text) {
            let html = escapeHtml(text);
            // Code blocks (``` ... ```)
            html = html.replace(/```(\w*)\n([\s\S]*?)```/g, (match, lang, code) => {
                return '<pre><code>' + code.trim() + '</code></pre>';
            });
            // Inline code (`...`)
            html = html.replace(/`([^`]+)`/g, '<code>$1</code>');
            // Bold (**...**)
            html = html.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
            // Italic (*...*)
            html = html.replace(/(?<!\*)\*([^*]+)\*(?!\*)/g, '<em>$1</em>');
            // Line breaks → paragraphs
            html = html.split('\n\n').map(p => {
                if (p.startsWith('<pre>') || p.startsWith('<h')) return p;
                return '<p>' + p.replace(/\n/g, '<br>') + '</p>';
            }).join('');
            return html;
        }

        // =============================================
        //  SIDEBAR TAB SWITCHING
        // =============================================
        function switchTab(tabName) {
            const sidebar = document.querySelector('.sidebar');
            
            if (currentTab === tabName && !isCollapsed) {
                isCollapsed = true;
                sidebar.classList.add('collapsed');
                document.getElementById('tab-' + tabName).classList.remove('active');
                return;
            }
            
            isCollapsed = false;
            sidebar.classList.remove('collapsed');
            currentTab = tabName;

            document.getElementById('tab-chat').classList.remove('active');
            document.getElementById('tab-explorer').classList.remove('active');
            document.getElementById('tab-' + tabName).classList.add('active');
            
            document.getElementById('panel-chat').style.display = 'none';
            document.getElementById('panel-explorer').style.display = 'none';
            document.getElementById('panel-' + tabName).style.display = 'flex';
        }

        // =============================================
        //  CUSTOM CONTEXT MENU
        // =============================================
        const contextMenu = document.getElementById('custom-context-menu');
        
        document.addEventListener('contextmenu', function(e) {
            e.preventDefault();
            contextMenu.style.display = 'block';
            let x = e.pageX;
            let y = e.pageY;
            if (x + contextMenu.offsetWidth > window.innerWidth) {
                x = window.innerWidth - contextMenu.offsetWidth;
            }
            if (y + contextMenu.offsetHeight > window.innerHeight) {
                y = window.innerHeight - contextMenu.offsetHeight;
            }
            contextMenu.style.left = x + 'px';
            contextMenu.style.top = y + 'px';
        });

        document.addEventListener('click', function(e) {
            contextMenu.style.display = 'none';
        });

        // =============================================
        //  PROJECT MANAGEMENT
        // =============================================
        async function fetchProjects() {
            const container = document.getElementById('project-list-container');
            container.innerHTML = '<div class="skeleton"></div><div class="skeleton" style="width:80%"></div>';
            try {
                const res = await fetch('/api/projects');
                const data = await res.json();
                currentProjectId = data.active_project_id;
                renderProjects(data.projects, data.active_project_id);
                fetchConversations();
            } catch (err) {
                console.error("Failed to fetch projects", err);
                showToast('Failed to load projects', 'error');
                container.innerHTML = '<div class="list-item" style="opacity: 0.5; padding: 8px;">Failed to load.</div>';
            }
        }

        function renderProjects(projects, activeId) {
            const container = document.getElementById('project-list-container');
            container.innerHTML = '';
            
            if (!projects || projects.length === 0) {
                container.innerHTML = '<div class="list-item" style="opacity: 0.5; padding: 8px;">No projects yet.</div>';
                return;
            }
            
            projects.forEach(p => {
                const isActive = p.id === activeId;
                const div = document.createElement('div');
                div.className = 'list-item' + (isActive ? ' active' : '');
                div.onclick = () => selectProject(p.id);
                div.innerHTML = `
                    <span class="item-icon">📁</span>
                    <div class="item-text">
                        <span class="item-title">${escapeHtml(p.name)}</span>
                        <span class="item-subtitle">${escapeHtml(p.path)}</span>
                    </div>
                    ${isActive ? '<span class="item-meta">Active</span>' : ''}
                    <div class="item-action" onclick="deleteProject(event, '${p.id}')" title="Delete Project">
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>
                    </div>
                `;
                container.appendChild(div);
            });
        }

        async function deleteProject(e, id) {
            e.stopPropagation();
            if(!confirm("Are you sure you want to remove this project?")) return;
            try {
                await fetch('/api/projects/' + id, { method: 'DELETE' });
                showToast('Project removed');
                fetchProjects();
                fetchExplorer();
            } catch(err) {
                console.error(err);
                showToast('Failed to remove project', 'error');
            }
        }

        async function selectProject(id) {
            try {
                await fetch('/api/projects/select', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({id: id})
                });
                currentProjectId = id;
                activeConversationId = null;
                fetchProjects();
                fetchExplorer();
                clearChat();
            } catch (err) {
                console.error(err);
                showToast('Failed to switch project', 'error');
            }
        }

        function clearChat() {
            const history = document.getElementById('chat-history');
            history.innerHTML = '<div style="text-align: center; color: var(--text-muted); opacity: 0.5; margin-top: auto; margin-bottom: auto;">Select or start a conversation.</div>';
        }
        
        // =============================================
        //  CONVERSATION MANAGEMENT
        // =============================================
        async function fetchConversations() {
            const container = document.getElementById('conversation-list-container');
            if(!currentProjectId) {
                container.innerHTML = '<div class="list-item" style="opacity: 0.5; padding: 8px;">No active project.</div>';
                return;
            }
            container.innerHTML = '<div class="skeleton"></div><div class="skeleton" style="width:70%"></div>';
            try {
                const res = await fetch('/api/projects/' + currentProjectId + '/conversations');
                const data = await res.json();
                renderConversations(data.conversations);
            } catch (err) {
                console.error(err);
                showToast('Failed to load conversations', 'error');
                container.innerHTML = '<div class="list-item" style="opacity: 0.5; padding: 8px;">Failed to load.</div>';
            }
        }
        
        function renderConversations(conversations) {
            const container = document.getElementById('conversation-list-container');
            container.innerHTML = '';
            
            if(!conversations || conversations.length === 0) {
                container.innerHTML = '<div class="list-item" style="opacity: 0.5; padding: 8px;">No conversations yet.</div>';
                return;
            }
            
            conversations.forEach(c => {
                const div = document.createElement('div');
                div.className = 'list-item' + (c.id === activeConversationId ? ' active' : '');
                div.onclick = () => selectConversation(c.id);
                div.innerHTML = `
                    <span class="item-icon" style="opacity: 0.7;">💬</span>
                    <div class="item-text">
                        <span class="item-title">${escapeHtml(c.title)}</span>
                        <span class="item-subtitle">${new Date(c.created_at * 1000).toLocaleString()}</span>
                    </div>
                    <div class="item-action" onclick="deleteConversation(event, '${c.id}')" title="Delete Conversation">
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg>
                    </div>
                `;
                container.appendChild(div);
            });
        }
        
        async function selectConversation(id) {
            activeConversationId = id;
            fetchConversations();
            await loadMessages();
        }

        async function loadMessages() {
            if(!activeConversationId || !currentProjectId) return;
            try {
                const res = await fetch(`/api/projects/${currentProjectId}/conversations/${activeConversationId}`);
                const data = await res.json();
                renderMessages(data.messages || []);
            } catch(e) {
                console.error(e);
                showToast('Failed to load messages', 'error');
            }
        }

        function renderMessages(messages) {
            const history = document.getElementById('chat-history');
            history.innerHTML = '';
            if(!messages || messages.length === 0) {
                history.innerHTML = '<div style="text-align: center; color: var(--text-muted); opacity: 0.5; margin-top: auto; margin-bottom: auto;">Start a conversation.</div>';
                return;
            }
            messages.forEach(msg => {
                const wrapper = document.createElement('div');
                wrapper.className = 'message-wrapper ' + (msg.role === 'user' ? 'user' : 'assistant');
                const content = msg.role === 'assistant' ? renderMarkdown(msg.content) : escapeHtml(msg.content);
                wrapper.innerHTML = `<div class="message-bubble">${content}</div>`;
                history.appendChild(wrapper);
            });
            history.scrollTop = history.scrollHeight;
        }

        function showThinkingIndicator() {
            const history = document.getElementById('chat-history');
            const wrapper = document.createElement('div');
            wrapper.className = 'message-wrapper assistant';
            wrapper.id = 'thinking-wrapper';
            wrapper.innerHTML = `<div class="thinking-indicator">
                <div class="thinking-dot"></div>
                <div class="thinking-dot"></div>
                <div class="thinking-dot"></div>
            </div>`;
            history.appendChild(wrapper);
            history.scrollTop = history.scrollHeight;
        }

        function removeThinkingIndicator() {
            const el = document.getElementById('thinking-wrapper');
            if (el) el.remove();
        }

        async function sendChatMessage() {
            if(!activeConversationId || !currentProjectId || isSending) return;
            const input = document.getElementById('chat-input');
            const content = input.value.trim();
            if(!content) return;
            
            isSending = true;
            pollingInterval = setInterval(checkPendingQuestion, 1000);
            input.value = '';
            input.style.height = 'auto';
            document.querySelector('.chat-input-box').classList.add('disabled');
            
            const history = document.getElementById('chat-history');
            if(history.innerHTML.includes('Start a conversation') || history.innerHTML.includes('Select or start')) history.innerHTML = '';
            
            // Render user message
            const userWrapper = document.createElement('div');
            userWrapper.className = 'message-wrapper user';
            userWrapper.innerHTML = `<div class="message-bubble">${escapeHtml(content)}</div>`;
            history.appendChild(userWrapper);
            history.scrollTop = history.scrollHeight;
            
            // Show thinking indicator
            showThinkingIndicator();
            
            try {
                const res = await fetch(`/api/projects/${currentProjectId}/conversations/${activeConversationId}/messages`, {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({content: content})
                });
                
                removeThinkingIndicator();
                
                if (!res.ok) {
                    const errData = await res.json().catch(() => ({}));
                    throw new Error(errData.detail || 'Request failed');
                }
                
                const data = await res.json();
                
                const aiWrapper = document.createElement('div');
                aiWrapper.className = 'message-wrapper assistant';
                aiWrapper.innerHTML = `<div class="message-bubble">${renderMarkdown(data.ai_message.content)}</div>`;
                history.appendChild(aiWrapper);
                history.scrollTop = history.scrollHeight;
                
                // Auto-rename conversation after first message
                await autoRenameConversation(content);
                
            } catch(e) {
                removeThinkingIndicator();
                console.error(e);
                showToast('Failed to send message: ' + e.message, 'error');
            } finally {
                clearInterval(pollingInterval);
                isSending = false;
                document.querySelector('.chat-input-box').classList.remove('disabled');
            }
        }

        async function checkPendingQuestion() {
            try {
                const res = await fetch('/api/question');
                if (res.ok) {
                    const data = await res.json();
                    if (data && data.title) {
                        clearInterval(pollingInterval);
                        showQuestionModal(data);
                    }
                }
            } catch (err) {
                console.error("Polling error", err);
            }
        }
        
        function showQuestionModal(matrix) {
            const overlay = document.createElement('div');
            overlay.className = 'question-overlay';
            overlay.id = 'active-question-overlay';
            
            let optionsHtml = '';
            if (matrix.options && Array.isArray(matrix.options)) {
                matrix.options.forEach(opt => {
                    optionsHtml += `
                        <div class="tradeoff-card" onclick="submitAnswer('${opt.id}')">
                            <h4>${escapeHtml(opt.title)}</h4>
                            ${opt.description ? `<p>${escapeHtml(opt.description)}</p>` : ''}
                            ${opt.implications && opt.implications.length > 0 ? `<ul>${opt.implications.map(i => `<li>${escapeHtml(i)}</li>`).join('')}</ul>` : ''}
                        </div>
                    `;
                });
            }

            overlay.innerHTML = `
                <div class="question-modal">
                    <div class="modal-header">
                        <h3 class="modal-title">${escapeHtml(matrix.title)}</h3>
                        ${matrix.description ? `<div class="modal-desc">${escapeHtml(matrix.description)}</div>` : ''}
                    </div>
                    <div class="tradeoff-options">
                        ${optionsHtml}
                    </div>
                </div>
            `;
            document.body.appendChild(overlay);
        }

        async function submitAnswer(answer) {
            const overlay = document.getElementById('active-question-overlay');
            if (overlay) overlay.remove();
            try {
                await fetch('/api/answer', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({answer: answer})
                });
            } catch (e) {
                console.error(e);
            }
        }

        async function autoRenameConversation(firstMessage) {
            if (!currentProjectId || !activeConversationId) return;
            try {
                // Check if this is a conversation still titled "New Chat"
                const res = await fetch(`/api/projects/${currentProjectId}/conversations/${activeConversationId}`);
                const conv = await res.json();
                if (conv.title === 'New Chat' && conv.messages && conv.messages.length <= 2) {
                    const newTitle = firstMessage.length > 40 ? firstMessage.substring(0, 40) + '...' : firstMessage;
                    await fetch(`/api/projects/${currentProjectId}/conversations/${activeConversationId}`, {
                        method: 'PATCH',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({ title: newTitle })
                    });
                    fetchConversations();
                }
            } catch(e) { /* silently fail */ }
        }
        
        // Chat textarea auto-resize + Enter to send
        document.getElementById('chat-input').addEventListener('input', function() {
            this.style.height = 'auto';
            this.style.height = (this.scrollHeight) + 'px';
        });
        
        document.getElementById('chat-input').addEventListener('keydown', function(e) {
            if(e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                sendChatMessage();
            }
        });
        
        async function createConversation() {
            if(!currentProjectId) {
                showToast('Select a project first', 'error');
                return;
            }
            try {
                const res = await fetch('/api/projects/' + currentProjectId + '/conversations', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({title: "New Chat"})
                });
                const newConv = await res.json();
                // Auto-select the newly created conversation
                activeConversationId = newConv.id;
                fetchConversations();
                clearChat();
                const history = document.getElementById('chat-history');
                history.innerHTML = '<div style="text-align: center; color: var(--text-muted); opacity: 0.5; margin-top: auto; margin-bottom: auto;">Start a conversation.</div>';
            } catch(err) {
                console.error(err);
                showToast('Failed to create conversation', 'error');
            }
        }
        
        async function deleteConversation(e, convId) {
            e.stopPropagation();
            if(!confirm("Are you sure you want to delete this conversation?")) return;
            if(!currentProjectId) return;
            try {
                await fetch('/api/projects/' + currentProjectId + '/conversations/' + convId, { method: 'DELETE' });
                if (activeConversationId === convId) {
                    activeConversationId = null;
                    clearChat();
                }
                showToast('Conversation deleted');
                fetchConversations();
            } catch(err) {
                console.error(err);
                showToast('Failed to delete conversation', 'error');
            }
        }

        // =============================================
        //  FILE EXPLORER
        // =============================================
        async function fetchExplorer() {
            const container = document.getElementById('explorer-container');
            container.innerHTML = '<div class="skeleton"></div><div class="skeleton" style="width:60%"></div><div class="skeleton" style="width:80%"></div>';
            try {
                const res = await fetch('/api/explorer');
                const data = await res.json();
                renderExplorer(data.files, document.getElementById('explorer-container'), 0, '');
            } catch (err) {
                console.error("Failed to fetch explorer", err);
                showToast('Failed to load file explorer', 'error');
                container.innerHTML = '<div style="padding: 8px; opacity: 0.5;">Failed to load.</div>';
            }
        }

        function getFileIcon(name) {
            const ext = name.split('.').pop().toLowerCase();
            const icons = {
                'py': '🐍', 'js': '📜', 'ts': '📘', 'html': '🌐', 'css': '🎨',
                'json': '📋', 'md': '📝', 'toml': '⚙️', 'yaml': '⚙️', 'yml': '⚙️',
                'c': '⚡', 'cpp': '⚡', 'rs': '🦀', 'go': '🔷', 'java': '☕',
                'txt': '📄', 'sh': '💻', 'bat': '💻', 'sql': '🗃️'
            };
            return icons[ext] || '📄';
        }

        function renderExplorer(files, container, padding, parentPath) {
            container.innerHTML = '';
            if(!files || files.length === 0) {
                if(padding === 0) container.innerHTML = '<div style="padding: 8px; opacity: 0.5;">Empty directory.</div>';
                return;
            }
            
            files.forEach(f => {
                const filePath = parentPath ? parentPath + '/' + f.name : f.name;
                const div = document.createElement('div');
                div.className = 'list-item';
                div.style.padding = `4px 8px`;
                div.style.paddingLeft = `${8 + (padding * 12)}px`;
                div.style.gap = '8px';
                
                const icon = f.type === 'dir' ? '📁' : getFileIcon(f.name);
                div.innerHTML = `
                    <span class="item-icon" style="opacity: 0.8; font-size: 14px;">${icon}</span>
                    <div class="item-text"><span class="item-title" style="font-size: 12px; font-family: monospace;">${escapeHtml(f.name)}</span></div>
                `;
                
                if (f.type === 'dir') {
                    const childrenContainer = document.createElement('div');
                    childrenContainer.style.display = 'none';
                    renderExplorer(f.children, childrenContainer, padding + 1, filePath);
                    
                    div.onclick = (e) => {
                        e.stopPropagation();
                        childrenContainer.style.display = childrenContainer.style.display === 'none' ? 'block' : 'none';
                    };
                    container.appendChild(div);
                    container.appendChild(childrenContainer);
                } else {
                    div.onclick = () => openFileInEditor(filePath, f.name);
                    container.appendChild(div);
                }
            });
        }

        // =============================================
        //  FILE EXPLORER → MONACO EDITOR
        // =============================================
        async function openFileInEditor(relativePath, fileName) {
            try {
                const res = await fetch('/api/file-content?path=' + encodeURIComponent(relativePath));
                if (!res.ok) {
                    const errData = await res.json().catch(() => ({}));
                    throw new Error(errData.detail || 'Failed to load file');
                }
                const data = await res.json();
                
                // Update Monaco editor
                if (window.monacoEditor) {
                    const model = window.monacoEditor.getModel();
                    monaco.editor.setModelLanguage(model, data.language || 'plaintext');
                    window.monacoEditor.setValue(data.content);
                }
                
                // Update tabs
                addOrSelectTab(relativePath, fileName, data.language || 'plaintext');
                
                // Update breadcrumbs
                updateBreadcrumbs(relativePath);
                
                try {
                    const statsRes = await fetch(`/api/projects/${currentProjectId}/file-stats?path=${encodeURIComponent(relativePath)}`);
                    if (statsRes.ok) {
                        const statsData = await statsRes.json();
                        const statAdd = document.querySelector('.stat-add');
                        const statRemove = document.querySelector('.stat-remove');
                        if (statAdd) statAdd.textContent = '+' + statsData.added;
                        if (statRemove) statRemove.textContent = '-' + statsData.removed;
                    }
                } catch (e) {
                    console.error("Failed to fetch file stats", e);
                }
                
            } catch(err) {
                console.error(err);
                showToast('Failed to open file: ' + err.message, 'error');
            }
        }

        function addOrSelectTab(path, name, language) {
            // Check if tab already exists
            const existing = openTabs.find(t => t.path === path);
            if (!existing) {
                openTabs.push({ path, name, language });
            }
            activeTabPath = path;
            renderTabs();
        }

        function closeTab(path, e) {
            if (e) e.stopPropagation();
            openTabs = openTabs.filter(t => t.path !== path);
            
            if (activeTabPath === path) {
                if (openTabs.length > 0) {
                    const newActive = openTabs[openTabs.length - 1];
                    activeTabPath = newActive.path;
                    openFileInEditor(newActive.path, newActive.name);
                } else {
                    activeTabPath = null;
                    if (window.monacoEditor) {
                        window.monacoEditor.setValue('// No file open');
                        monaco.editor.setModelLanguage(window.monacoEditor.getModel(), 'plaintext');
                    }
                    updateBreadcrumbs('');
                }
            }
            renderTabs();
        }

        function renderTabs() {
            const tabsList = document.querySelector('.tabs-list');
            tabsList.innerHTML = '';
            
            if (openTabs.length === 0) {
                tabsList.innerHTML = '<div class="editor-tab active"><span class="tab-icon-code">&lt;/&gt;</span><span class="tab-filename">Welcome</span></div>';
                return;
            }
            
            openTabs.forEach(t => {
                const tab = document.createElement('div');
                tab.className = 'editor-tab' + (t.path === activeTabPath ? ' active' : '');
                tab.onclick = () => openFileInEditor(t.path, t.name);
                tab.innerHTML = `
                    <span class="tab-icon-code">&lt;/&gt;</span>
                    <span class="tab-filename">${escapeHtml(t.name)}</span>
                    <span class="tab-close" onclick="closeTab('${t.path.replace(/'/g, "\\'")}', event)">&times;</span>
                `;
                tabsList.appendChild(tab);
            });
        }

        // =============================================
        //  BREADCRUMB DROPDOWN LOGIC
        // =============================================
        async function fetchDirForBreadcrumb(path, anchorElement) {
            document.querySelectorAll('.crumb-dropdown').forEach(e => e.remove());
            if (!currentProjectId) return;
            
            try {
                const res = await fetch('/api/explorer');
                const data = await res.json();
                
                let targetNode = { children: data.files };
                if (path) {
                    const parts = path.split('/');
                    for (const part of parts) {
                        if (targetNode.children) {
                            targetNode = targetNode.children.find(c => c.name === part && c.type === 'dir');
                        }
                        if (!targetNode) break;
                    }
                }
                
                if (!targetNode || !targetNode.children || targetNode.children.length === 0) {
                    showToast('Directory is empty', 'error');
                    return;
                }
                
                const dropdown = document.createElement('div');
                dropdown.className = 'crumb-dropdown hidden-scrollbar';
                
                targetNode.children.forEach(child => {
                    const item = document.createElement('div');
                    item.className = 'crumb-dropdown-item';
                    const icon = child.type === 'dir' ? '📁' : getFileIcon(child.name);
                    item.innerHTML = `<span class="crumb-dd-icon">${icon}</span> ${escapeHtml(child.name)}`;
                    
                    item.onclick = (e) => {
                        e.stopPropagation();
                        dropdown.remove();
                        const childPath = path ? path + '/' + child.name : child.name;
                        if (child.type !== 'dir') {
                            openFileInEditor(childPath, child.name);
                        }
                    };
                    dropdown.appendChild(item);
                });
                
                anchorElement.appendChild(dropdown);
                
                setTimeout(() => {
                    const closer = (e) => {
                        if (!dropdown.contains(e.target)) {
                            dropdown.remove();
                            document.removeEventListener('click', closer);
                        }
                    };
                    document.addEventListener('click', closer);
                }, 10);
                
            } catch (err) {
                console.error(err);
                showToast('Failed to load directory', 'error');
            }
        }

        function updateBreadcrumbs(filePath) {
            const breadcrumbsLeft = document.querySelector('.breadcrumbs-left');
            if (!filePath) {
                breadcrumbsLeft.innerHTML = '<span class="crumb clickable" onclick="fetchDirForBreadcrumb(\'\', this)">Aeve</span>';
                return;
            }
            const parts = filePath.split('/');
            let html = '<span class="crumb clickable" onclick="fetchDirForBreadcrumb(\'\', this)">Aeve</span>';
            let currentPath = '';
            
            parts.forEach((part, i) => {
                html += '<svg class="crumb-separator" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"></polyline></svg>';
                
                if (i === parts.length - 1) {
                    html += '<span class="tab-icon-code small">&lt;/&gt;</span>';
                    html += `<span class="crumb active">${escapeHtml(part)}</span>`;
                } else {
                    currentPath += (currentPath ? '/' : '') + part;
                    const pathStr = currentPath.replace(/'/g, "\\'");
                    html += `<span class="crumb clickable" onclick="fetchDirForBreadcrumb('${pathStr}', this)">${escapeHtml(part)}</span>`;
                }
            });
            breadcrumbsLeft.innerHTML = html;
        }

        // =============================================
        //  ADD PROJECT MODAL
        // =============================================
        function openAddProjectModal() {
            document.getElementById('add-project-modal').style.display = 'flex';
        }
        function closeAddProjectModal() {
            document.getElementById('add-project-modal').style.display = 'none';
            document.getElementById('proj-name').value = '';
            document.getElementById('proj-path').value = '';
        }

        async function browseFolder() {
            const pathInput = document.getElementById('proj-path');
            const currentPath = pathInput.value.trim();
            if (!currentPath) {
                showToast('Enter a path to validate', 'error');
                return;
            }
            try {
                const res = await fetch('/api/browse-folder', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ path: currentPath })
                });
                if (!res.ok) {
                    const errData = await res.json().catch(() => ({}));
                    throw new Error(errData.detail || 'Invalid path');
                }
                const data = await res.json();
                if (data.path) {
                    pathInput.value = data.path;
                    showToast('Path validated ✓');
                }
            } catch (err) {
                console.error(err);
                showToast('Invalid directory path: ' + err.message, 'error');
            }
        }

        async function submitAddProject() {
            const name = document.getElementById('proj-name').value.trim();
            const path = document.getElementById('proj-path').value.trim();
            if(!name || !path) {
                showToast('Please fill in both fields', 'error');
                return;
            }
            
            try {
                const res = await fetch('/api/projects', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({name, path})
                });
                if (!res.ok) {
                    const errData = await res.json().catch(() => ({}));
                    throw new Error(errData.detail || 'Failed to add project');
                }
                closeAddProjectModal();
                showToast('Project added ✓');
                fetchProjects();
                fetchExplorer();
            } catch (err) {
                console.error(err);
                showToast('Failed to add project: ' + err.message, 'error');
            }
        }

        // =============================================
        //  SETTINGS MODAL & PANEL SWITCHING
        // =============================================
        function openSettingsModal() {
            document.getElementById('settings-modal').style.display = 'flex';
            loadSettingsData();
        }
        function closeSettingsModal() {
            document.getElementById('settings-modal').style.display = 'none';
        }

        function switchSettingsPanel(panelName) {
            // Hide all panels
            document.querySelectorAll('.settings-panel').forEach(p => p.classList.remove('active'));
            // Show target panel
            const target = document.getElementById('settings-panel-' + panelName);
            if (target) target.classList.add('active');
            
            // Update nav active state
            document.querySelectorAll('.settings-nav-item').forEach(item => item.classList.remove('active'));
            const navItem = document.querySelector(`.settings-nav-item[data-panel="${panelName}"]`);
            if (navItem) navItem.classList.add('active');
        }

        // =============================================
        //  SETTINGS: LOAD & SAVE
        // =============================================
        async function loadSettingsData() {
            try {
                const res = await fetch('/api/settings');
                const settings = await res.json();
                
                // Populate Models
                const models = settings.models || {};
                document.getElementById('setting-router-model').value = models.router_model || '';
                document.getElementById('setting-thinking-model').value = models.thinking_model || '';
                document.getElementById('setting-flagship-model').value = models.flagship_model || '';
                document.getElementById('setting-vector-model').value = models.vector_model || '';
                document.getElementById('setting-reranker-model').value = models.reranker_model || '';
                
                // Populate API Keys (show placeholder if key is default)
                const keys = settings.api_keys || {};
                const setKeyField = (id, value) => {
                    const el = document.getElementById(id);
                    el.value = (value && value !== 'your_api_key_here') ? value : '';
                };
                setKeyField('setting-gemini-key', keys.GEMINI_API_KEY);
                setKeyField('setting-anthropic-key', keys.ANTHROPIC_API_KEY);
                setKeyField('setting-openai-key', keys.OPENAI_API_KEY);
                setKeyField('setting-brave-key', keys.BRAVE_API_KEY);
                
            } catch(err) {
                console.error(err);
                showToast('Failed to load settings', 'error');
            }
        }

        async function saveModels() {
            const models = {
                router_model: document.getElementById('setting-router-model').value.trim(),
                thinking_model: document.getElementById('setting-thinking-model').value.trim(),
                flagship_model: document.getElementById('setting-flagship-model').value.trim(),
                vector_model: document.getElementById('setting-vector-model').value.trim(),
                reranker_model: document.getElementById('setting-reranker-model').value.trim(),
            };
            try {
                const res = await fetch('/api/settings', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ models })
                });
                if (!res.ok) throw new Error('Save failed');
                showToast('Models saved ✓');
            } catch(err) {
                console.error(err);
                showToast('Failed to save models', 'error');
            }
        }

        async function saveApiKeys() {
            const api_keys = {
                GEMINI_API_KEY: document.getElementById('setting-gemini-key').value.trim(),
                ANTHROPIC_API_KEY: document.getElementById('setting-anthropic-key').value.trim(),
                OPENAI_API_KEY: document.getElementById('setting-openai-key').value.trim(),
                BRAVE_API_KEY: document.getElementById('setting-brave-key').value.trim(),
            };
            try {
                const res = await fetch('/api/settings', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ api_keys })
                });
                if (!res.ok) throw new Error('Save failed');
                showToast('API Keys saved ✓');
            } catch(err) {
                console.error(err);
                showToast('Failed to save API keys', 'error');
            }
        }

        function toggleKeyVisibility(inputId) {
            const input = document.getElementById(inputId);
            input.type = input.type === 'password' ? 'text' : 'password';
        }

        // =============================================
        //  THEME
        // =============================================
        async function loadTheme() {
            try {
                const res = await fetch('/api/theme');
                const theme = await res.json();
                applyThemeToRoot(theme);
                
                document.getElementById('theme-bg-dark').value = theme.bg_dark;
                document.getElementById('theme-bg-main').value = theme.bg_main;
                document.getElementById('theme-bg-hover').value = theme.bg_hover;
                document.getElementById('theme-text-primary').value = theme.text_primary;
                document.getElementById('theme-text-secondary').value = theme.text_secondary;
                document.getElementById('theme-border-color').value = theme.border_color;
                document.getElementById('theme-accent-blue').value = theme.accent_blue;
            } catch (err) { console.error("Failed to load theme", err); }
        }

        function applyThemeToRoot(theme) {
            document.documentElement.style.setProperty('--bg-sidebar', theme.bg_dark);
            document.documentElement.style.setProperty('--bg-topbar', theme.bg_dark);
            document.documentElement.style.setProperty('--bg-main', theme.bg_main);
            document.documentElement.style.setProperty('--accent-hover', theme.bg_hover);
            document.documentElement.style.setProperty('--text-primary', theme.text_primary);
            document.documentElement.style.setProperty('--text-muted', theme.text_secondary);
            document.documentElement.style.setProperty('--border-color', theme.border_color);
            document.documentElement.style.setProperty('--accent-blue', theme.accent_blue);
        }

        async function saveTheme() {
            const theme = {
                bg_dark: document.getElementById('theme-bg-dark').value,
                bg_main: document.getElementById('theme-bg-main').value,
                bg_hover: document.getElementById('theme-bg-hover').value,
                text_primary: document.getElementById('theme-text-primary').value,
                text_secondary: document.getElementById('theme-text-secondary').value,
                border_color: document.getElementById('theme-border-color').value,
                accent_blue: document.getElementById('theme-accent-blue').value,
            };
            
            try {
                await fetch('/api/theme', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify(theme)
                });
                applyThemeToRoot(theme);
                showToast('Theme applied ✓');
                closeSettingsModal();
            } catch (err) {
                console.error("Failed to save theme", err);
                showToast('Failed to save theme', 'error');
            }
        }

        // =============================================
        //  RESIZER LOGIC
        // =============================================
        function initResizer(resizerId, leftElementId, isSidebar) {
            const resizer = document.getElementById(resizerId);
            const leftEl = document.getElementById(leftElementId);
            let isResizing = false;

            resizer.addEventListener('mousedown', (e) => {
                isResizing = true;
                resizer.classList.add('resizing');
                document.body.style.cursor = 'col-resize';
                leftEl.style.transition = 'none';
                e.preventDefault();
            });

            window.addEventListener('mousemove', (e) => {
                if (!isResizing) return;
                
                if (isSidebar) {
                    if (leftEl.classList.contains('collapsed')) return;
                    let newWidth = e.clientX;
                    if (newWidth < 200) newWidth = 200;
                    if (newWidth > 800) newWidth = 800;
                    
                    leftEl.style.width = newWidth + 'px';
                    leftEl.style.minWidth = newWidth + 'px';
                    
                    const panels = leftEl.querySelectorAll('.sidebar-list');
                    panels.forEach(p => {
                        p.style.width = (newWidth - 48) + 'px';
                        p.style.minWidth = (newWidth - 48) + 'px';
                    });
                } else {
                    const offset = e.clientX - leftEl.getBoundingClientRect().left;
                    if (offset > 200 && offset < window.innerWidth - 200) {
                        leftEl.style.flex = 'none';
                        leftEl.style.width = offset + 'px';
                    }
                }
            });

            window.addEventListener('mouseup', () => {
                if (isResizing) {
                    isResizing = false;
                    resizer.classList.remove('resizing');
                    document.body.style.cursor = '';
                    leftEl.style.transition = '';
                }
            });
        }

        initResizer('resizer-sidebar', 'sidebar', true);
        initResizer('resizer-chat', 'workspace-chat', false);

        // =============================================
        //  INITIALIZATION
        // =============================================
        loadTheme();
        fetchProjects();
        fetchExplorer();
    