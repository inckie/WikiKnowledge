/**
 * WikiKnowledge — Shared Utilities
 */

const Utils = {
    /**
     * Debounce a function call.
     */
    debounce(fn, delay = 300) {
        let timer;
        return (...args) => {
            clearTimeout(timer);
            timer = setTimeout(() => fn(...args), delay);
        };
    },

    /**
     * Generate a URL-safe slug from text.
     */
    slugify(text) {
        return text
            .toLowerCase()
            .replace(/[^\w\s-]/g, '')
            .replace(/\s+/g, '-')
            .replace(/-+/g, '-')
            .trim();
    },

    /**
     * Convert a slug back to a human-readable string.
     */
    unslugify(slug) {
        return slug
            .replace(/-/g, ' ')
            .replace(/\b\w/g, char => char.toUpperCase());
    },

    /**
     * Format an ISO date string for display.
     */
    formatDate(isoString) {
        if (!isoString) return '';
        const d = new Date(isoString);
        return d.toLocaleDateString('en-US', {
            year: 'numeric',
            month: 'short',
            day: 'numeric',
            hour: '2-digit',
            minute: '2-digit',
        });
    },

    /**
     * Escape HTML special characters.
     */
    escapeHtml(text) {
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    },

    /**
     * Show a temporary toast notification.
     */
    toast(message, type = 'info') {
        const existing = document.querySelector('.toast');
        if (existing) existing.remove();

        const toast = document.createElement('div');
        toast.className = `toast toast-${type}`;
        toast.textContent = message;
        toast.style.cssText = `
            position: fixed;
            bottom: 24px;
            right: 24px;
            padding: 12px 20px;
            border-radius: 8px;
            font-size: 0.875rem;
            font-family: var(--font-sans);
            color: white;
            z-index: 1000;
            animation: fadeIn 0.3s ease;
            box-shadow: 0 4px 12px rgba(0,0,0,0.4);
            background: ${type === 'error' ? '#ef4444' : type === 'success' ? '#10b981' : '#6366f1'};
        `;
        document.body.appendChild(toast);
        setTimeout(() => {
            toast.style.opacity = '0';
            toast.style.transition = 'opacity 0.3s';
            setTimeout(() => toast.remove(), 300);
        }, 3000);
    },

    /**
     * Determine source type, badge styling, label, and icon for an article.
     */
    getSourceInfo(article) {
        const obj = typeof article === 'object' && article !== null ? article : {};
        const sourceType = obj.source_type || 'native';

        switch (sourceType) {
            case 'drive':
                return {
                    type: 'drive',
                    badgeClass: 'drive',
                    badgeText: 'Drive',
                    icon: '☁️',
                    label: 'Google Drive Document'
                };
            case 'code':
                return {
                    type: 'code',
                    badgeClass: 'code',
                    badgeText: 'Code',
                    icon: '💻',
                    label: 'Source Code'
                };
            case 'markdown':
                return {
                    type: 'markdown',
                    badgeClass: 'markdown',
                    badgeText: 'Markdown',
                    icon: '📄',
                    label: 'Markdown Document'
                };
            case 'plan':
                return {
                    type: 'plan',
                    badgeClass: 'plan',
                    badgeText: 'Plan',
                    icon: '📋',
                    label: 'WikiPlan Item'
                };
            case 'native':
                return {
                    type: 'native',
                    badgeClass: 'native',
                    badgeText: 'Wiki',
                    icon: obj.type === 'category' ? '📁' : '📄',
                    label: 'Wiki Article'
                };
            default:
                return {
                    type: 'source',
                    badgeClass: 'source',
                    badgeText: 'Source',
                    icon: '🔌',
                    label: 'External Source'
                };
        }
    },
};