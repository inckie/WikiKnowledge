/**
 * WikiKnowledge — API Client
 */

const API = {
    BASE: '/api',

    async _fetch(path, options = {}) {
        const url = `${this.BASE}${path}`;
        const resp = await fetch(url, {
            headers: { 'Content-Type': 'application/json', ...options.headers },
            ...options,
        });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({ detail: resp.statusText }));
            throw new Error(err.detail || `HTTP ${resp.status}`);
        }
        if (resp.status === 204) return null;
        return resp.json();
    },

    // --- Articles ---

    async fetchArticles(params = {}) {
        const query = new URLSearchParams(params).toString();
        return this._fetch(`/articles${query ? '?' + query : ''}`);
    },

    async fetchArticle(id) {
        return this._fetch(`/articles/${encodeURIComponent(id)}`);
    },

    async createArticle(data) {
        return this._fetch('/articles', {
            method: 'POST',
            body: JSON.stringify(data),
        });
    },

    async updateArticle(id, data) {
        return this._fetch(`/articles/${encodeURIComponent(id)}`, {
            method: 'PUT',
            body: JSON.stringify(data),
        });
    },

    async deleteArticle(id) {
        return this._fetch(`/articles/${encodeURIComponent(id)}`, {
            method: 'DELETE',
        });
    },

    async fetchBacklinks(id) {
        return this._fetch(`/articles/${encodeURIComponent(id)}/backlinks`);
    },

    /** Items of connected WikiPlan plans, or only those that link to an article. */
    async fetchPlanItems(article = null) {
        return this._fetch(`/plan-items${article ? `?article=${encodeURIComponent(article)}` : ''}`);
    },

    // --- History (only if fetchCapabilities().history) ---

    async fetchCapabilities() {
        return this._fetch('/capabilities');
    },

    async fetchHistory(id) {
        return this._fetch(`/articles/${encodeURIComponent(id)}/history`);
    },

    async fetchRevision(id, revision) {
        return this._fetch(`/articles/${encodeURIComponent(id)}/history/${revision}`);
    },

    async fetchRevisionDiff(id, revision, against) {
        return this._fetch(`/articles/${encodeURIComponent(id)}/history/${revision}/diff?against=${against}`);
    },

    async restoreRevision(id, revision, baseModified) {
        return this._fetch(`/articles/${encodeURIComponent(id)}/history/${revision}/restore`, {
            method: 'POST',
            body: JSON.stringify({ base_modified: baseModified }),
        });
    },

    async fetchDeletedArticles() {
        return this._fetch('/deleted-articles');
    },

    async undeleteArticle(key) {
        return this._fetch(`/deleted-articles/${encodeURIComponent(key)}/restore`, { method: 'POST' });
    },

    // --- Search & Discovery ---

    async fetchTags() {
        return this._fetch('/tags');
    },

    async fetchCategories() {
        return this._fetch('/categories');
    },

    async search(query) {
        return this._fetch(`/search?q=${encodeURIComponent(query)}`);
    },

    // --- Graph ---

    async fetchGraph() {
        return this._fetch('/graph');
    },

    async fetchSubgraph(id, depth = 2) {
        return this._fetch(`/graph/${encodeURIComponent(id)}?depth=${depth}`);
    },

    async fetchCategoryTree() {
        return this._fetch('/graph/categories');
    },

    async getStats() {
        return this._fetch('/stats');
    },

    // --- Resources ---

    async fetchResources() {
        return this._fetch('/resources');
    },

    async fetchResource(id) {
        return this._fetch(`/resources/${encodeURIComponent(id)}`);
    },

    async uploadResource(formData) {
        const url = `${this.BASE}/resources`;
        const resp = await fetch(url, {
            method: 'POST',
            body: formData, // No Content-Type header, let browser set multipart/form-data boundary
        });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({ detail: resp.statusText }));
            throw new Error(err.detail || `HTTP ${resp.status}`);
        }
        return resp.json();
    },

    async deleteResource(id) {
        return this._fetch(`/resources/${encodeURIComponent(id)}`, {
            method: 'DELETE',
        });
    },

    async updateResourceMetadata(resourceId, data) {
        return this._fetch(`/resources/${encodeURIComponent(resourceId)}/metadata`, {
            method: 'PUT',
            body: JSON.stringify(data),
        });
    },

    async replaceResource(resourceId, formData) {
        const url = `${this.BASE}/resources/${encodeURIComponent(resourceId)}`;
        const resp = await fetch(url, {
            method: 'PUT',
            body: formData, // No Content-Type header, let browser set multipart/form-data boundary
        });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({ detail: resp.statusText }));
            throw new Error(err.detail || `HTTP ${resp.status}`);
        }
        return resp.json();
    },

    async replaceResourceFile(resourceId, fileOrBlob, contentType) {
        const url = `${this.BASE}/resources/${encodeURIComponent(resourceId)}/file`;
        const headers = {};
        if (contentType) {
            headers['Content-Type'] = contentType;
        }
        const resp = await fetch(url, {
            method: 'PUT',
            headers,
            body: fileOrBlob,
        });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({ detail: resp.statusText }));
            throw new Error(err.detail || `HTTP ${resp.status}`);
        }
        return resp.json();
    },

    // --- AI Integration ---

    async getAISettings() {
        return this._fetch('/ai/settings');
    },

    async saveAISettings(data) {
        return this._fetch('/ai/settings', {
            method: 'POST',
            body: JSON.stringify(data),
        });
    },

    async fetchAIModels(url, apiKey) {
        return this._fetch('/ai/models', {
            method: 'POST',
            body: JSON.stringify({ url, api_key: apiKey }),
        });
    },

    async sendAIChat(prompt, context = {}) {
        return this._fetch('/ai/chat', {
            method: 'POST',
            body: JSON.stringify({ prompt, context }),
        });
    },

    // --- Knowledge Sources ---

    async getSources() {
        return this._fetch('/sources');
    },

    async updateSourcePath(id, path) {
        return this._fetch(`/sources/${encodeURIComponent(id)}/path`, {
            method: 'PUT',
            body: JSON.stringify({ path }),
        });
    },

    async rescanSources() {
        return this._fetch('/sources/rescan', {
            method: 'POST',
        });
    },

    async updateDriveArticleMetadata(sourceId, articleId, tags, categories) {
        return this._fetch(`/sources/${encodeURIComponent(sourceId)}/articles/${encodeURIComponent(articleId)}/metadata`, {
            method: 'PUT',
            body: JSON.stringify({ tags, categories }),
        });
    },

    // --- Embedding Search ---

    async getEmbeddingSettings() {
        return this._fetch('/search/embedding/settings');
    },

    async saveEmbeddingSettings(enabled) {
        return this._fetch('/search/embedding/settings', {
            method: 'POST',
            body: JSON.stringify({ enabled }),
        });
    },

    async rebuildEmbeddingIndex() {
        return this._fetch('/search/embedding/rebuild', {
            method: 'POST',
        });
    },

    // --- Statistics and Knowledge Base Health ---

    async getStats() {
        return this._fetch('/stats');
    },
};
