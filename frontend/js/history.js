/**
 * WikiKnowledge — Article history and deleted articles
 */

const ArticleHistory = {
    _articleId: null,
    _modified: null,

    /**
     * List the revisions of an article.
     */
    async open(articleId) {
        this._articleId = articleId;
        const link = `<a href="#/article/${encodeURIComponent(articleId)}">${Utils.escapeHtml(articleId)}</a>`;
        this._render(`${link} <span class="separator">›</span> <span>History</span>`, 'History', '');

        try {
            const [article, revisions] = await Promise.all([
                API.fetchArticle(articleId),
                API.fetchHistory(articleId),
            ]);
            if (this._articleId !== articleId) return;
            this._modified = article.modified;
            document.getElementById('history-heading').textContent = `History of "${article.title}"`;
            const list = document.getElementById('history-list');
            list.innerHTML = revisions.map((r, i) => this._revisionHtml(r, i === 0)).join('');
            list.querySelectorAll('.history-item').forEach((item) => this._bindRevision(item));
        } catch (e) {
            this._showError(e);
        }
    },

    /**
     * List deleted articles.
     */
    async openDeleted() {
        this._articleId = null;
        this._render('<a href="#/">Home</a> <span class="separator">›</span> <span>Deleted articles</span>', 'Deleted Articles', '');

        try {
            const deleted = await API.fetchDeletedArticles();
            const list = document.getElementById('history-list');
            list.innerHTML = deleted.map((d) => `
                <div class="history-item" data-key="${Utils.escapeHtml(d.key)}" data-id="${Utils.escapeHtml(d.id)}">
                    <div class="history-row">
                        <div class="history-info">
                            <strong>${Utils.escapeHtml(d.title)}</strong>
                            <span class="type-badge ${d.type}">${d.type}</span>
                            <div class="history-details">${Utils.escapeHtml(d.id)} · deleted by ${Utils.escapeHtml(d.author)} · ${Utils.formatDate(d.deleted)}</div>
                        </div>
                        <div class="history-buttons">
                            <button class="btn btn-ghost" data-action="undelete">↩️ Restore</button>
                        </div>
                    </div>
                </div>`).join('') || '<p class="history-empty">No deleted articles.</p>';

            list.querySelectorAll('[data-action="undelete"]').forEach((button) => {
                button.addEventListener('click', () => {
                    const { key, id } = button.closest('.history-item').dataset;
                    this._restore(button, id, () => API.undeleteArticle(key));
                });
            });
        } catch (e) {
            this._showError(e);
        }
    },

    _revisionHtml(r, isCurrent) {
        const labels = { create: 'Created', update: 'Edited', rename: 'Renamed', delete: 'Deleted', restore: 'Restored' };
        const renamed = r.operation === 'rename' ? ` to ${Utils.escapeHtml(r.article_id)}` : '';
        // A deleted revision has the same text as the one before it.
        const restore = isCurrent || r.operation === 'delete' ? '' :
            '<button class="btn btn-ghost" data-action="restore">↩️ Restore</button>';
        return `
            <div class="history-item" data-revision="${r.revision}">
                <div class="history-row">
                    <div class="history-info">
                        <strong>${labels[r.operation] || Utils.escapeHtml(r.operation)}${renamed}</strong>
                        ${isCurrent ? '<span class="history-current">current</span>' : ''}
                        <div class="history-details">#${r.revision} · ${Utils.escapeHtml(r.author)} · ${Utils.formatDate(r.saved)}</div>
                    </div>
                    <div class="history-buttons">
                        <button class="btn btn-ghost" data-action="previous">Changes</button>
                        ${isCurrent ? '' : '<button class="btn btn-ghost" data-action="current">Compare to current</button>'}
                        <button class="btn btn-ghost" data-action="view">View</button>
                        ${restore}
                    </div>
                </div>
                <div class="history-detail hidden"></div>
            </div>`;
    },

    _bindRevision(item) {
        const articleId = this._articleId;
        const revision = Number(item.dataset.revision);
        item.querySelectorAll('button').forEach((button) => {
            const action = button.dataset.action;
            button.addEventListener('click', () => {
                if (action === 'restore') {
                    this._restore(button, articleId, () => API.restoreRevision(articleId, revision, this._modified));
                } else {
                    this._toggleDetail(item, button, articleId, revision, action);
                }
            });
        });
    },

    /**
     * Show a diff or the full text under a revision. A second click closes it.
     */
    async _toggleDetail(item, button, articleId, revision, action) {
        const detail = item.querySelector('.history-detail');
        const wasOpen = button.classList.contains('active');
        item.querySelectorAll('button').forEach((b) => b.classList.remove('active'));
        detail.classList.add('hidden');
        if (wasOpen) return;

        button.classList.add('active');
        try {
            let html;
            if (action === 'view') {
                const article = await API.fetchRevision(articleId, revision);
                html = `<div class="markdown-body">${Viewer.render(article.content)}</div>`;
            } else {
                const { diff } = await API.fetchRevisionDiff(articleId, revision, action);
                html = this.diffHtml(diff);
            }
            // Another button may have been pressed in the meantime.
            if (!button.classList.contains('active')) return;
            detail.innerHTML = html;
            detail.classList.remove('hidden');
            if (action === 'view' && Viewer.renderMermaid) Viewer.renderMermaid();
        } catch (e) {
            button.classList.remove('active');
            Utils.toast(e.message, 'error');
        }
    },

    diffHtml(diff) {
        if (!diff) return '<p class="history-empty">No changes in the text.</p>';
        const kinds = { '+': 'added', '-': 'removed', '@': 'hunk' };
        const lines = diff.split('\n').map((line) =>
            `<div class="diff-line ${kinds[line[0]] || ''}">${Utils.escapeHtml(line[0] === '@' ? '⋯' : line) || '&nbsp;'}</div>`);
        return `<div class="history-diff">${lines.join('')}</div>`;
    },

    async _restore(button, articleId, request) {
        button.disabled = true;
        try {
            await request();
            Utils.toast(`Restored "${articleId}"`, 'success');
            await App._loadArticles();
            App._loadSidebarContent('articles');
            window.location.hash = `#/article/${encodeURIComponent(articleId)}`;
        } catch (e) {
            button.disabled = false;
            Utils.toast(`Restore failed: ${e.message}`, 'error');
        }
    },

    _render(breadcrumb, heading, body) {
        document.getElementById('history-breadcrumb').innerHTML = breadcrumb;
        document.getElementById('history-heading').textContent = heading;
        document.getElementById('history-list').innerHTML = body;
    },

    _showError(e) {
        document.getElementById('history-list').innerHTML =
            `<p class="history-empty">Failed to load: ${Utils.escapeHtml(e.message)}</p>`;
    },
};
