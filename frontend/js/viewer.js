/**
 * WikiKnowledge — Markdown Viewer
 * 
 * Renders markdown with wiki-link resolution and human/AI block indicators.
 */

const Viewer = {
    /** All known article IDs (populated on init) */
    _knownArticles: new Set(),
    _planItems: new Map(), // plan items by ID, which links find but lists of articles leave out
    /** All known resource metadata keyed by ID */
    _knownResources: new Map(),
    /** Currently displayed article ID */
    _currentArticleId: null,
    /** Scrollspy cleanup callback */
    _scrollspyCleanup: null,

    /**
     * Update the set of known article IDs for link resolution.
     */
    setPlanItems(items) {
        this._planItems = new Map(items.map(item => [item.id, item]));
    },

    setKnownArticles(articles) {
        this._knownArticles = new Set(articles.map(a => a.id));
    },

    /**
     * Update the map of known resources for file link resolution.
     * @param {Array} resources - Array of resource metadata objects
     */
    setKnownResources(resources) {
        this._knownResources = new Map(resources.map(r => [r.id, r]));
    },

    /**
     * Render markdown content to HTML with wiki-link support.
     * @param {string} markdown - Raw markdown content
     * @returns {string} HTML string
     */
    render(markdown, isPreview = false) {
        if (!markdown) return '';

        // Protect code blocks from wiki-link processing
        const codeBlocks = [];
        let processed = markdown.replace(/(```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`]+`)/g, (match) => {
            codeBlocks.push(match);
            return `__WK_CODE_${codeBlocks.length - 1}__`;
        });

        // Stash $$...$$ / $...$ math behind placeholders so marked cannot mangle
        // backslashes/underscores in LaTeX (code blocks are already protected above).
        const math = [];
        processed = this._extractMath(processed, math);

        // Pre-process: convert [[file:...]] links first, then [[wiki-links]]
        processed = this._processFileLinks(processed);
        processed = this._processWikiLinks(processed);

        // Restore code blocks
        processed = processed.replace(/__WK_CODE_(\d+)__/g, (match, index) => {
            return codeBlocks[parseInt(index, 10)];
        });

        // Render markdown
        let html = marked.parse(processed, {
            gfm: true,
            breaks: false,
        });

        // Post-process: mark human/AI blocks on the generated HTML
        html = this._processContentBlocks(html);

        // Post-process: convert transclusion comment markers into boxed elements
        html = this._processTransclusionBlocks(html);

        // Convert any unexpanded ![[...]] embeds into placeholder cards only in live editor preview
        if (isPreview) {
            html = this._processTransclusionPlaceholders(html);
        }

        // Process mermaid code blocks
        html = html.replace(/<pre><code class="(?:[^"]*?\s+)?language-mermaid(?:\s+[^"]*?)?">([\s\S]*?)<\/code><\/pre>/gi, (match, code) => {
            // Keep HTML entities (&lt;, &gt;, &quot;, &amp;) intact so the browser's DOM parser
            // does not interpret text placeholders (e.g. <appId>, <1MB) as broken unclosed HTML tags.
            // Mermaid's internal parser natively decodes HTML entities via entityDecode().
            let processed = code;

            // Resolve file and wiki links within mermaid diagrams
            processed = this._processFileLinks(processed);
            processed = this._processWikiLinks(processed);

            return `<div class="mermaid">${processed}</div>`;
        });

        // Last: swap math placeholders for KaTeX output (after all HTML regex passes)
        return this._restoreMath(html, math);
    },

    /**
     * Replace $$display$$ and $inline$ math with placeholders.
     * Inline rules follow Pandoc so prices survive ("$5 and $10" is NOT math):
     * the opening $ must not be followed by whitespace, the closing $ must not be
     * preceded by whitespace or followed by a digit, and `\$` is a literal dollar.
     * @param {string} text
     * @param {Array<{tex: string, display: boolean}>} store - receives extracted items
     */
    _extractMath(text, store) {
        const stash = (tex, display) => {
            store.push({ tex: tex.trim(), display });
            return `WKMATHPH${store.length - 1}PH`;
        };
        return text
            .replace(/(?<!\\)\$\$([\s\S]+?)(?<!\\)\$\$/g, (m, tex) => stash(tex, true))
            .replace(/(?<![\\$])\$(?![\s$])((?:\\.|[^$\\\n])+?)(?<![\s\\])\$(?![\d$])/g, (m, tex) => stash(tex, false));
    },

    /**
     * Render stashed math with KaTeX. Falls back to the escaped source if KaTeX is
     * not loaded (e.g. CDN blocked) so content is never lost.
     */
    _restoreMath(html, store) {
        if (!store.length) return html;
        return html.replace(/WKMATHPH(\d+)PH/g, (m, idx) => {
            const { tex, display } = store[parseInt(idx, 10)];
            if (window.katex) {
                try {
                    return window.katex.renderToString(tex, {
                        displayMode: display,
                        throwOnError: false,
                        output: 'htmlAndMathml',
                    });
                } catch (e) {
                    console.warn('KaTeX render error:', e);
                }
            }
            const delim = display ? '$$' : '$';
            return `<span class="math-fallback">${Utils.escapeHtml(delim + tex + delim)}</span>`;
        });
    },

    /**
     * Replace [[file:resource-id]] and [[file:resource-id|display]] with
     * inline images or download links.
     */
    _processFileLinks(text) {
        return text.replace(/\[\[file:([^\[\]|]+?)(?:\|([^\[\]]+?))?\]\]/gi, (match, resourceId, displayText) => {
            resourceId = resourceId.trim();
            let resource = this._knownResources.get(resourceId);
            if (!resource) {
                // Fallback: try matching with or without extension
                for (const [id, res] of this._knownResources.entries()) {
                    if (id.split('.')[0] === resourceId.split('.')[0]) {
                        resource = res;
                        break;
                    }
                }
            }
            const display = displayText ? displayText.trim() : (resource ? resource.title : resourceId);

            if (!resource) {
                return `<a class="wiki-link missing file-link" title="Resource not found: ${Utils.escapeHtml(resourceId)}">${Utils.escapeHtml(display)}</a>`;
            }

            const fileUrl = `/api/resources/${encodeURIComponent(resource.id)}/file`;

            if (resource.mime_type && resource.mime_type.startsWith('image/')) {
                // Render images inline
                const alt = resource.description || display;
                return `<figure class="wiki-resource-figure"><img class="wiki-resource-img" src="${fileUrl}" alt="${Utils.escapeHtml(alt)}" title="${Utils.escapeHtml(display)}" loading="lazy"><figcaption>${Utils.escapeHtml(display)}</figcaption></figure>`;
            } else {
                // Render non-image resources as download links
                const icon = this._getResourceIcon(resource.mime_type);
                return `<a class="wiki-link file-link" href="${fileUrl}" target="_blank" title="${Utils.escapeHtml(resource.description || display)}">${icon} ${Utils.escapeHtml(display)}</a>`;
            }
        });
    },

    /**
     * Get an appropriate icon emoji for a MIME type.
     */
    _getResourceIcon(mimeType) {
        if (!mimeType) return '📎';
        if (mimeType.startsWith('audio/')) return '🎵';
        if (mimeType.startsWith('video/')) return '🎬';
        if (mimeType.startsWith('text/')) return '📄';
        if (mimeType.includes('pdf')) return '📕';
        return '📎';
    },

    /**
     * Replace [[target]] and [[target|display]] with clickable HTML links.
     */
    _processWikiLinks(text) {
        return text.replace(/(?<!\!)\[\[(?!file:)([^\[\]|]+?)(?:\|([^\[\]]+?))?\]\]/gi, (match, targetId, displayText) => {
            targetId = targetId.trim();
            let display = displayText ? displayText.trim() : targetId;
            
            let articlePart = targetId;
            let anchorPart = '';
            if (targetId.includes('#')) {
                const hashIndex = targetId.indexOf('#');
                articlePart = targetId.substring(0, hashIndex).trim();
                anchorPart = targetId.substring(hashIndex + 1).trim();
            }
            
            const isSameArticleAnchor = !articlePart && Boolean(anchorPart);
            const effectiveArticleId = articlePart || this._currentArticleId || '';
            const planItem = this._planItems.get(effectiveArticleId);
            if (planItem && !displayText) display = planItem.title;
            const exists = isSameArticleAnchor || Boolean(planItem) || this._knownArticles.has(effectiveArticleId);
            let cssClass = exists ? 'wiki-link' : 'wiki-link missing';
            let icon = '';
            
            const isSrc = effectiveArticleId.startsWith('src:');
            const isGDrive = effectiveArticleId.startsWith('gdrive:');
            
            if (isSrc || isGDrive) {
                cssClass += ' source-link';
                if (!exists) {
                    icon = '<span class="source-icon disconnected" title="Source Disconnected" style="font-size: 0.9em; margin-right: 2px; color: var(--text-muted);">⊘</span>';
                    cssClass = cssClass.replace('missing', 'disconnected');
                    return `<span class="${cssClass}" data-article-id="${Utils.escapeHtml(effectiveArticleId)}">${icon}${Utils.escapeHtml(display)}</span>`;
                } else {
                    const sourceIconStr = planItem ? '📋' : isSrc ? '🔌' : '☁️';
                    const sourceTitle = planItem ? `Plan item, ${Utils.escapeHtml(planItem.status.replace('_', ' '))}`
                        : isSrc ? 'External Source Code' : 'Google Drive Document';
                    icon = `<span class="source-icon" title="${sourceTitle}" style="font-size: 0.9em; margin-right: 2px;">${sourceIconStr}</span>`;
                }
            }
            
            const href = anchorPart 
                ? `#/article/${encodeURIComponent(effectiveArticleId)}#${encodeURIComponent(anchorPart)}`
                : `#/article/${encodeURIComponent(effectiveArticleId)}`;
            
            return `<a class="${cssClass}" href="${href}" data-article-id="${Utils.escapeHtml(effectiveArticleId)}">${icon}${Utils.escapeHtml(display)}</a>`;
        });
    },

    /**
     * Wrap human:start/end and ai:start/end blocks with visual indicators.
     */
    _processContentBlocks(text) {
        text = text.replace(
            /<!--\s*human:start\s*-->([\s\S]*?)<!--\s*human:end\s*-->/gi,
            '<div class="block-human"><span class="block-badge human">✍️ Human</span>\n$1</div>'
        );
        text = text.replace(
            /<!--\s*ai:start\s*-->([\s\S]*?)<!--\s*ai:end\s*-->/gi,
            '<div class="block-ai"><span class="block-badge ai">🤖 AI</span>\n$1</div>'
        );
        return text;
    },

    /**
     * Convert transclusion comment markers into boxed elements with "Go to Source" button.
     */
    _processTransclusionBlocks(text) {
        return text.replace(
            /<!--\s*transclusion:start\s+([\s\S]*?)-->([\s\S]*?)<!--\s*transclusion:end\s*-->/gi,
            (match, attrStr, content) => {
                const attrs = {};
                attrStr.replace(/(\w+)="([^"]*)"/g, (_, k, v) => {
                    attrs[k] = v;
                });

                const isDisconnected = attrs.disconnected === 'true';
                const isError = attrs.error === 'true';

                if (isDisconnected) {
                    const label = attrs.label || attrs.id || 'External Source';
                    const icon = attrs.icon || '⊘';
                    return `
                        <div class="transclusion-box disconnected" data-source-id="${Utils.escapeHtml(attrs.id || '')}">
                            <div class="transclusion-header">
                                <div class="transclusion-title">
                                    <span class="source-icon disconnected" title="Source Disconnected">${icon}</span>
                                    <span class="transclusion-badge disconnected">Source Disconnected</span>
                                    <span class="transclusion-source-label">${Utils.escapeHtml(label)}</span>
                                </div>
                            </div>
                            <div class="transclusion-body disconnected-body">
                                <p class="transclusion-notice"><em>The external knowledge source for this content is currently disconnected. Reconnect the source in Settings to view this content.</em></p>
                            </div>
                        </div>
                    `;
                }

                if (isError) {
                    return `
                        <div class="transclusion-box error" data-source-id="${Utils.escapeHtml(attrs.id || '')}">
                            <div class="transclusion-header">
                                <div class="transclusion-title">
                                    <span class="transclusion-icon">${attrs.icon || '⚠️'}</span>
                                    <span class="transclusion-source-label">${Utils.escapeHtml(attrs.label || 'Transclusion Error')}</span>
                                </div>
                                ${attrs.url ? `<a class="transclusion-jump-btn" href="${Utils.escapeHtml(attrs.url)}">Go to Source ↗</a>` : ''}
                            </div>
                        </div>
                    `;
                }

                const sourceLabel = attrs.label || attrs.id || 'Transcluded Content';
                const jumpUrl = attrs.url || `#/article/${encodeURIComponent(attrs.id || '')}`;
                const icon = attrs.icon || '📑';
                const badge = attrs.badge ? `<span class="transclusion-badge">${Utils.escapeHtml(attrs.badge)}</span>` : '';

                return `
                    <div class="transclusion-box" data-source-id="${Utils.escapeHtml(attrs.id || '')}">
                        <div class="transclusion-header" title="Click to collapse/expand">
                            <div class="transclusion-title">
                                <button type="button" class="transclusion-collapse-btn" aria-label="Toggle collapse" aria-expanded="true">
                                    <svg class="transclusion-chevron" viewBox="0 0 24 24" width="14" height="14" stroke="currentColor" stroke-width="2.5" fill="none" stroke-linecap="round" stroke-linejoin="round">
                                        <polyline points="6 9 12 15 18 9"></polyline>
                                    </svg>
                                </button>
                                <span class="transclusion-icon">${icon}</span>
                                ${badge}
                                <span class="transclusion-source-label">${Utils.escapeHtml(sourceLabel)}</span>
                            </div>
                            <div class="transclusion-actions">
                                <a class="transclusion-jump-btn" href="${Utils.escapeHtml(jumpUrl)}" title="Open original source">Go to Source ↗</a>
                            </div>
                        </div>
                        <div class="transclusion-body">
                            ${content.trim()}
                        </div>
                    </div>
                `;
            }
        );
    },

    /**
     * Replace unexpanded ![[...]] links with preview placeholders (used in live editor preview).
     */
    _processTransclusionPlaceholders(text) {
        // Protect <pre> and <code> blocks from placeholder conversion
        const codeElements = [];
        let protectedText = text.replace(/(<pre[\s\S]*?<\/pre>|<code[\s\S]*?<\/code>)/gi, (m) => {
            codeElements.push(m);
            return `__WK_CODE_HTML_${codeElements.length - 1}__`;
        });

        protectedText = protectedText.replace(/!\[\[([^\[\]|]+?)(?:\|([^\[\]]+?))?\]\]/gi, (match, targetSpec, display) => {
            const label = display ? display.trim() : targetSpec.trim();
            const articlePart = targetSpec.includes('#') ? targetSpec.substring(0, targetSpec.indexOf('#')).trim() : targetSpec.trim();
            const jumpUrl = `#/article/${encodeURIComponent(articlePart)}`;
            return `
                <div class="transclusion-box placeholder">
                    <div class="transclusion-header">
                        <div class="transclusion-title">
                            <span class="transclusion-icon">📑</span>
                            <span class="transclusion-badge">Transclusion</span>
                            <span class="transclusion-source-label">${Utils.escapeHtml(label)}</span>
                        </div>
                        <a class="transclusion-jump-btn" href="${Utils.escapeHtml(jumpUrl)}" title="Go to target">Go to Source ↗</a>
                    </div>
                    <div class="transclusion-body">
                        <p class="transclusion-notice"><em>Transcluded content will render when viewing the saved article.</em></p>
                    </div>
                </div>
            `;
        });

        return protectedText.replace(/__WK_CODE_HTML_(\d+)__/g, (_, idx) => codeElements[parseInt(idx, 10)]);
    },

    /**
     * Display an article in the viewer.
     * @param {Object} article - Full article object from API
     */
    async show(article) {
        this._currentArticleId = article.id;

        // Clean up previous scrollspy observer/listener
        if (this._scrollspyCleanup) {
            this._scrollspyCleanup();
            this._scrollspyCleanup = null;
        }

        // Render metadata, breadcrumb, and body
        document.getElementById('article-meta').innerHTML = this._renderMeta(article);
        document.getElementById('article-breadcrumb').innerHTML = this._renderBreadcrumb(article);

        if (article.type === 'resource') {
            document.getElementById('article-body').innerHTML = this._renderResourcePage(article);
        } else {
            document.getElementById('article-body').innerHTML = this.render(article.expanded_content || article.content);
        }

        // Process headers, anchors, and floating ToC
        this._setupHeadersAndToc(article.id);

        // Render category-specific section or clear it
        const categorySectionEl = document.getElementById('category-section');
        if (article.type === 'category') {
            categorySectionEl.innerHTML = this._renderCategorySection(article);
        } else {
            categorySectionEl.innerHTML = '';
        }

        // Render backlinks for all article types
        await this._renderBacklinks(article);

        // Render any mermaid diagrams
        this.renderMermaid();
    },

    /** HTML tags Mermaid labels legitimately use; anything else is treated as literal text. */
    _MERMAID_HTML_TAGS: new Set([
        'a', 'b', 'i', 'u', 's', 'em', 'strong', 'br', 'hr', 'p', 'div', 'span',
        'small', 'big', 'sub', 'sup', 'code', 'pre', 'img', 'ul', 'ol', 'li', 'font', 'mark',
    ]),

    /**
     * Escape pseudo-tags such as `<appId>` or `List<int>` into Mermaid entity codes so the
     * label shows the text instead of the HTML sanitizer silently deleting it.
     * Real formatting tags (<b>, <br/>, ...) and Mermaid syntax (`<-->`, `<<interface>>`)
     * are left alone.
     * @param {string} src - decoded Mermaid source
     * @returns {string}
     */
    escapeMermaidPseudoTags(src) {
        return src.replace(/(?<!<)<(\/?)([A-Za-z][\w:-]*)([^<>\n]*?)(\/?)>(?!>)/g, (m, close, name, rest, selfClose) => {
            if (this._MERMAID_HTML_TAGS.has(name.toLowerCase())) return m;
            return `#lt;${close}${name}${rest}${selfClose}#gt;`;
        });
    },

    /**
     * Best-effort syntax repair for flowcharts that Mermaid's strict grammar rejects:
     * quotes edge labels (`-->|text (x)|`) and node labels (`A[text (x)]`, `A{text (x)}`)
     * that contain parentheses. Only ever applied after the original source failed to parse.
     * Non-flowchart diagrams are returned unchanged.
     * @param {string} src - decoded Mermaid source
     * @returns {string}
     */
    repairMermaidSource(src) {
        const firstLine = src.split('\n').find(l => l.trim() && !l.trim().startsWith('%%')) || '';
        if (!/^\s*(flowchart|graph)\b/i.test(firstLine)) return src;
        const quote = (s) => `"${s.replace(/"/g, '#quot;')}"`;
        return src
            // Edge labels: -->|label|, ---|label|, -.->|label|, ==>|label|, <-->|label|
            .replace(/((?:--+|==+|-\.+-?)[>ox-]?)\s*\|([^|\n"]+)\|/g, (m, arrow, label) =>
                /[()[\]{}]/.test(label) ? `${arrow}|${quote(label)}|` : m)
            // Rectangular node labels: ID[text (x)]  (leaves ID[(db)], ID[[sub]], ID[/trap/] alone)
            .replace(/(\b[\w.-]+)\[(?![[("/\\>])([^[\]"\n]*[()][^[\]"\n]*)\]/g, (m, id, label) => `${id}[${quote(label)}]`)
            // Diamond node labels: ID{text (x)}
            .replace(/(\b[\w.-]+)\{(?![{"])([^{}"\n]*[()][^{}"\n]*)\}/g, (m, id, label) => `${id}{${quote(label)}}`);
    },

    /**
     * Pick the first Mermaid source variant that parses:
     * pseudo-tags escaped, then as written, then syntax-repaired.
     * @param {string} source - decoded Mermaid source
     * @returns {Promise<{ok: boolean, source: string, error?: string}>}
     */
    async resolveMermaidSource(source) {
        const escaped = this.escapeMermaidPseudoTags(source);
        const candidates = [...new Set([escaped, source, this.repairMermaidSource(escaped), this.repairMermaidSource(source)])];
        let error = '';
        for (const candidate of candidates) {
            try {
                if (await window.mermaid.parse(candidate, { suppressErrors: true })) {
                    return { ok: true, source: candidate };
                }
            } catch (e) {
                error = String(e && e.message || e);
            }
        }
        // suppressErrors hides the message; re-parse the original once to report it.
        if (!error) {
            try { await window.mermaid.parse(source); } catch (e) { error = String(e && e.message || e); }
        }
        return { ok: false, source, error: error || 'Unknown Mermaid syntax error' };
    },

    /** Decode a `.mermaid` element back to Mermaid text (HTML entities decoded, injected links kept). */
    _mermaidSourceFromElement(el) {
        const ta = document.createElement('textarea');
        ta.innerHTML = el.innerHTML;
        return ta.value.replace(/<br\s*\/?>/gi, '<br/>').trim();
    },

    _mermaidErrorHtml(source, error) {
        return `<div class="mermaid-error">
            <div class="mermaid-error-title">⚠️ Mermaid diagram could not be rendered</div>
            <pre class="mermaid-error-msg">${Utils.escapeHtml(error)}</pre>
            <details><summary>Show diagram source</summary><pre class="mermaid-error-src">${Utils.escapeHtml(source)}</pre></details>
        </div>`;
    },

    _mermaidSeq: 0,

    /**
     * Render all not-yet-processed `.mermaid` blocks. Each block is validated first, so one
     * broken diagram shows a readable error box instead of Mermaid's "bomb" graphic.
     */
    async renderMermaid(root = document) {
        if (!window.mermaid) return;
        const blocks = Array.from(root.querySelectorAll('.mermaid:not([data-wk-rendered])'));
        for (const el of blocks) {
            el.setAttribute('data-wk-rendered', '1');
            const source = this._mermaidSourceFromElement(el);
            const resolved = await this.resolveMermaidSource(source);
            if (!resolved.ok) {
                el.classList.add('mermaid-failed');
                el.innerHTML = this._mermaidErrorHtml(source, resolved.error);
                continue;
            }
            const id = `wk-mermaid-${++this._mermaidSeq}`;
            try {
                const { svg, bindFunctions } = await window.mermaid.render(id, resolved.source);
                el.innerHTML = svg;
                if (bindFunctions) bindFunctions(el);
            } catch (e) {
                console.warn('Mermaid render error:', e);
                const leftover = document.getElementById(`d${id}`) || document.getElementById(id);
                if (leftover) leftover.remove();
                el.classList.add('mermaid-failed');
                el.innerHTML = this._mermaidErrorHtml(source, String(e && e.message || e));
            }
        }
    },

    _renderMeta(article) {
        const parts = [];

        const sourceInfo = Utils.getSourceInfo(article);

        if (sourceInfo.type !== 'native') {
            parts.push(`<div class="meta-group"><span class="source-badge ${sourceInfo.badgeClass}" title="${sourceInfo.label}">${sourceInfo.badgeText}</span></div><div class="meta-divider"></div>`);
        }

        parts.push(`<div class="meta-group"><span class="meta-label">Type</span><span class="chip chip-type">${article.type}</span></div>`);
        if (article.mime_type) {
            parts.push(`<div class="meta-divider"></div><div class="meta-group"><span class="meta-label">MIME Type</span><span class="chip" style="background:var(--bg-tertiary); border:1px solid var(--border-color); padding: 2px 8px; border-radius: 4px; font-size: var(--text-xs);">${Utils.escapeHtml(article.mime_type)}</span></div>`);
        }
        if (article.tags && article.tags.length) {
            const tagChips = article.tags.map(t => `<span class="chip chip-tag" onclick="App.filterByTag('${Utils.escapeHtml(t)}')">${Utils.escapeHtml(t)}</span>`).join('');
            parts.push(`<div class="meta-divider"></div><div class="meta-group"><span class="meta-label">Tags</span>${tagChips}</div>`);
        }
        if (article.categories && article.categories.length) {
            const catChips = article.categories.map(c => `<a class="chip chip-category" href="#/article/${encodeURIComponent(c)}">${Utils.escapeHtml(c)}</a>`).join('');
            parts.push(`<div class="meta-divider"></div><div class="meta-group"><span class="meta-label">Categories</span>${catChips}</div>`);
        }
        if (article.modified) {
            parts.push(`<div class="meta-divider"></div><div class="meta-group"><span class="meta-label">Modified</span><span style="font-size: var(--text-xs); color: var(--text-muted);">${Utils.formatDate(article.modified)}</span></div>`);
        }
        return parts.join('');
    },

    _renderBreadcrumb(article) {
        const parts = [`<a href="#/">Home</a>`, `<span class="separator">›</span>`];
        if (article.categories && article.categories.length) {
            const cat = article.categories[0];
            parts.push(`<a href="#/article/${encodeURIComponent(cat)}">${Utils.escapeHtml(cat)}</a>`);
            parts.push(`<span class="separator">›</span>`);
        }
        parts.push(`<span>${Utils.escapeHtml(article.title || article.id)}</span>`);
        return parts.join(' ');
    },

    _renderResourcePage(resource) {
        const fileUrl = `/api/resources/${encodeURIComponent(resource.id)}/file`;
        let previewHtml = '';

        if (resource.mime_type && resource.mime_type.startsWith('image/')) {
            previewHtml = `
                <div class="resource-media-preview" style="text-align: center; background: var(--bg-tertiary); border: 1px solid var(--border-color); border-radius: var(--radius-lg); padding: var(--space-6); margin-bottom: var(--space-6); box-shadow: var(--shadow-inner);">
                    <a href="${fileUrl}" target="_blank" title="Click to view full size">
                        <img src="${fileUrl}" alt="${Utils.escapeHtml(resource.title)}" style="max-width: 100%; max-height: 500px; object-fit: contain; border-radius: var(--radius-md); box-shadow: var(--shadow-sm); background: #ffffff;">
                    </a>
                    <div style="margin-top: var(--space-3); font-size: var(--text-sm); color: var(--text-muted);">
                        <a href="${fileUrl}" target="_blank" style="color: var(--accent-primary); text-decoration: none;">🔍 View original file (${Utils.escapeHtml(resource.filename)})</a>
                    </div>
                </div>
            `;
        } else {
            const icon = this._getResourceIcon(resource.mime_type);
            previewHtml = `
                <div class="resource-media-preview" style="text-align: center; background: var(--bg-tertiary); border: 1px solid var(--border-color); border-radius: var(--radius-lg); padding: var(--space-8); margin-bottom: var(--space-6);">
                    <div style="font-size: 4rem; margin-bottom: var(--space-3);">${icon}</div>
                    <h3 style="margin-bottom: var(--space-2); color: var(--text-normal);">${Utils.escapeHtml(resource.filename)}</h3>
                    <p style="color: var(--text-muted); font-size: var(--text-sm); margin-bottom: var(--space-4);">MIME Type: ${Utils.escapeHtml(resource.mime_type || 'unknown')}</p>
                    <a class="btn btn-primary" href="${fileUrl}" target="_blank" style="display: inline-flex; align-items: center; gap: 8px;">
                        📥 Download File
                    </a>
                </div>
            `;
        }

        const descriptionHtml = resource.description ? `
            <h2 style="margin-bottom: var(--space-3); border-bottom: 1px solid var(--border-color); padding-bottom: var(--space-2);">Summary</h2>
            <div style="font-size: var(--text-base); line-height: 1.6; color: var(--text-normal); margin-bottom: var(--space-6);">
                ${this.render(resource.description)}
            </div>
        ` : '';

        const relatedHtml = resource.related && resource.related.length ? `
            <h2 style="margin-bottom: var(--space-3); border-bottom: 1px solid var(--border-color); padding-bottom: var(--space-2);">Related Articles</h2>
            <div style="display: flex; flex-direction: column; gap: var(--space-2); margin-bottom: var(--space-6);">
                ${resource.related.map(rel => `
                    <div class="related-item">
                        <span class="item-icon leaf"></span>
                        <a class="wiki-link" href="#/article/${encodeURIComponent(rel)}">${Utils.escapeHtml(rel)}</a>
                    </div>
                `).join('')}
            </div>
        ` : '';

        const embedHtml = `
            <h2 style="margin-bottom: var(--space-3); border-bottom: 1px solid var(--border-color); padding-bottom: var(--space-2);">File Usage</h2>
            <p style="color: var(--text-muted); font-size: var(--text-sm); margin-bottom: var(--space-3);">To embed this resource in any wiki article, use the following syntax:</p>
            <pre style="background: var(--bg-tertiary); border: 1px solid var(--border-color); padding: var(--space-3); border-radius: var(--radius-md); font-family: monospace; color: var(--accent-primary);">[[file:${Utils.escapeHtml(resource.id)}|${Utils.escapeHtml(resource.title)}]]</pre>
        `;

        return `
            <div class="resource-info-page">
                <h1 style="margin-bottom: var(--space-6); color: var(--text-normal);">${Utils.escapeHtml(resource.title)}</h1>
                ${previewHtml}
                ${descriptionHtml}
                ${relatedHtml}
                ${embedHtml}
            </div>
        `;
    },

    _renderCategorySection(article) {
        const dirtyIndicator = article.is_dirty ?
            `<span class="dirty-indicator" title="This category might be outdated. One or more of its articles have been modified more recently than this overview.">⚠️</span>` :
            '';

        const subArticles = (article.sub_articles || []).map(sub => {
            const unmentionedClass = sub.is_unmentioned ? 'unmentioned' : '';
            const iconClass = sub.type === 'category' ? 'item-icon category' : 'item-icon';
            const newerIcon = sub.is_newer ? `<span class="newer-indicator" title="Modified more recently than the category article" style="margin-left: 6px; font-size: 0.9em; cursor: help;">✨</span>` : '';
            
            const sourceInfo = Utils.getSourceInfo(sub);
            const sourceBadge = sourceInfo.type !== 'native' ?
                `<span class="source-badge ${sourceInfo.badgeClass}" title="${sourceInfo.label}">${sourceInfo.badgeText}</span>` : '';
            const tagChips = sub.tags && sub.tags.length ?
                `<span class="sub-article-tags">${sub.tags.slice(0, 3).map(t => `<span class="mini-tag">#${Utils.escapeHtml(t)}</span>`).join('')}</span>` : '';

            return `
                <div class="sub-article-item ${unmentionedClass}">
                    <span class="${iconClass}"></span>
                    ${sourceBadge}
                    <a href="#/article/${encodeURIComponent(sub.id)}">${Utils.escapeHtml(sub.title)}</a>
                    ${tagChips}
                    ${newerIcon}
                </div>
            `;
        }).join('');

        return `
            <div class="category-section-title">
                <span>Sub-articles</span>
                ${dirtyIndicator}
            </div>
            <div>${subArticles}</div>
        `;
    },

    async _renderBacklinks(article) {
        const container = document.getElementById('article-backlinks');
        try {
            let [backlinks, planned] = await Promise.all([
                API.fetchBacklinks(article.id),
                API.fetchPlanItems(article.id).catch(() => []),
            ]);

            // For categories, filter out backlinks from their own sub-articles
            if (article.type === 'category' && article.sub_articles) {
                const subArticleIds = new Set(article.sub_articles.map(sa => sa.id));
                backlinks = backlinks.filter(bl => !subArticleIds.has(bl.source_id));
            }

            // Deduplicate by source_id
            const uniqueBacklinks = [];
            const seen = new Set();
            for (const bl of backlinks) {
                if (!seen.has(bl.source_id)) {
                    seen.add(bl.source_id);
                    uniqueBacklinks.push(bl);
                }
            }

            if (!uniqueBacklinks.length && !planned.length) {
                container.innerHTML = '';
                return;
            }

            const items = uniqueBacklinks.map(bl => {
                const title = bl.source_title || bl.source_id;
                return `<a class="backlink-item" href="#/article/${encodeURIComponent(bl.source_id)}">
                    ← ${Utils.escapeHtml(title)}
                </a>`;
            }).join('');

            const planItems = planned.map(item => {
                const finished = ['done', 'cancelled'].includes(item.status);
                return `<a class="backlink-item${finished ? ' finished' : ''}" href="#/article/${encodeURIComponent(item.id)}">
                    ← ${Utils.escapeHtml(item.title)} (${Utils.escapeHtml(item.status.replace('_', ' '))})
                </a>`;
            }).join('');

            container.innerHTML = (items && `
                <div class="backlinks-title">🔗 What Links Here (${uniqueBacklinks.length})</div>
                <div>${items}</div>
            `) + (planItems && `
                <div class="backlinks-title">📋 In the Plan (${planned.length})</div>
                <div>${planItems}</div>
            `);
        } catch (e) {
            container.innerHTML = '';
            console.error('Failed to render backlinks:', e);
        }
    },

    /**
     * Heading text without anchor icons. KaTeX output is flattened per `mode`:
     * 'source' -> `$tex$` (original markdown), 'visible' -> rendered glyph text only.
     */
    _headingText(heading, mode) {
        const clone = heading.cloneNode(true);
        clone.querySelectorAll('.heading-anchor').forEach(a => a.remove());
        clone.querySelectorAll('.katex').forEach(k => {
            let replacement;
            if (mode === 'source') {
                const ann = k.querySelector('annotation[encoding="application/x-tex"]');
                replacement = ann ? `$${ann.textContent}$` : k.textContent;
            } else {
                const vis = k.querySelector('.katex-html');
                replacement = vis ? vis.textContent : k.textContent;
            }
            k.replaceWith(document.createTextNode(replacement));
        });
        return clone.textContent.trim();
    },

    /**
     * Process headers in article-body: add IDs, anchor links with copy function, and generate ToC.
     */
    _setupHeadersAndToc(articleId) {
        const bodyEl = document.getElementById('article-body');
        const tocEl = document.getElementById('article-toc');
        if (!bodyEl) return;

        const headings = Array.from(bodyEl.querySelectorAll('h1, h2, h3, h4, h5, h6')).filter(h => !h.closest('.transclusion-box'));
        if (!headings.length) {
            if (tocEl) {
                tocEl.innerHTML = '';
                tocEl.classList.add('hidden');
            }
            return;
        }

        const seenSlugs = new Map();
        const headingList = [];

        headings.forEach((heading, idx) => {
            heading.classList.add('heading-with-anchor');

            // Slug source: heading text with math as its original `$tex$` (stable, matches
            // pre-KaTeX anchors). ToC label: visible text only (no hidden MathML duplicate).
            const text = this._headingText(heading, 'source') || heading.textContent.trim();
            const label = this._headingText(heading, 'visible') || text;

            let baseSlug = Utils.slugify(text) || `section-${idx + 1}`;
            let count = seenSlugs.get(baseSlug) || 0;
            let slug = count === 0 ? baseSlug : `${baseSlug}-${count + 1}`;
            seenSlugs.set(baseSlug, count + 1);

            heading.id = slug;

            // Remove existing anchor if any
            const existingAnchor = heading.querySelector('.heading-anchor');
            if (existingAnchor) existingAnchor.remove();

            // Create anchor element
            const anchor = document.createElement('a');
            anchor.className = 'heading-anchor';
            anchor.href = `#/article/${encodeURIComponent(articleId)}#${encodeURIComponent(slug)}`;
            anchor.setAttribute('aria-label', `Copy link to "${text}"`);
            anchor.setAttribute('title', 'Copy link to this section');
            anchor.innerHTML = `
                <svg class="anchor-icon" viewBox="0 0 24 24" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"></path>
                    <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"></path>
                </svg>
                <span class="anchor-tooltip">Copied!</span>
            `;

            anchor.addEventListener('click', (e) => {
                e.preventDefault();
                const hash = `#/article/${encodeURIComponent(articleId)}#${encodeURIComponent(slug)}`;
                const fullUrl = `${window.location.origin}${window.location.pathname}${window.location.search}${hash}`;

                if (window.location.hash !== hash) {
                    history.pushState(null, '', hash);
                }

                if (navigator.clipboard && navigator.clipboard.writeText) {
                    navigator.clipboard.writeText(fullUrl).then(() => {
                        this._showAnchorCopied(anchor);
                        Utils.toast('Link copied to clipboard!', 'success');
                    }).catch(() => {
                        this._fallbackCopyText(fullUrl);
                        this._showAnchorCopied(anchor);
                    });
                } else {
                    this._fallbackCopyText(fullUrl);
                    this._showAnchorCopied(anchor);
                }

                this.scrollToAnchor(slug);
            });

            heading.appendChild(anchor);

            const level = parseInt(heading.tagName.substring(1), 10);
            headingList.push({
                id: slug,
                text: label,
                level: level,
                element: heading
            });
        });

        // Render Floating ToC
        this._renderFloatingToc(articleId, headingList);
    },

    _showAnchorCopied(anchor) {
        anchor.classList.add('copied');
        setTimeout(() => {
            anchor.classList.remove('copied');
        }, 1600);
    },

    _fallbackCopyText(text) {
        const textarea = document.createElement('textarea');
        textarea.value = text;
        textarea.style.position = 'fixed';
        textarea.style.opacity = '0';
        document.body.appendChild(textarea);
        textarea.select();
        try {
            document.execCommand('copy');
            Utils.toast('Link copied to clipboard!', 'success');
        } catch (err) {
            console.error('Copy fallback failed', err);
        }
        textarea.remove();
    },

    /**
     * Scroll smoothly to a specific anchor ID and trigger highlight pulse.
     */
    scrollToAnchor(anchorId) {
        if (!anchorId) return;
        const decoded = decodeURIComponent(anchorId);
        const target = document.getElementById(decoded) || document.getElementById(anchorId);
        if (target) {
            target.scrollIntoView({ behavior: 'smooth', block: 'start' });
            target.classList.remove('heading-highlight');
            void target.offsetWidth; // force reflow
            target.classList.add('heading-highlight');
            setTimeout(() => {
                target.classList.remove('heading-highlight');
            }, 2000);

            this._updateActiveTocLink(decoded);
        }
    },

    /**
     * Render floating collapsible Table of Contents widget.
     */
    _renderFloatingToc(articleId, headingList) {
        const tocEl = document.getElementById('article-toc');
        if (!tocEl) return;

        // Hide if fewer than 2 headings
        if (headingList.length < 2) {
            tocEl.innerHTML = '';
            tocEl.classList.add('hidden');
            return;
        }

        tocEl.classList.remove('hidden');

        // Check stored collapsed preference (default to collapsed on small screens, expanded or saved on desktop)
        const storedState = localStorage.getItem('wk_toc_collapsed');
        const defaultCollapsed = window.innerWidth <= 1024;
        const isCollapsed = storedState !== null ? storedState === 'true' : defaultCollapsed;

        tocEl.innerHTML = `
            <div id="toc-pill" class="toc-pill-btn ${isCollapsed ? '' : 'hidden'}" title="Expand Table of Contents">
                <span class="toc-pill-icon">📑</span>
                <span>Contents</span>
                <span class="toc-pill-count">${headingList.length}</span>
            </div>
            <div id="toc-panel" class="toc-panel ${isCollapsed ? 'hidden' : ''}">
                <div class="toc-header">
                    <div class="toc-header-title">
                        <span>📑</span>
                        <span>Contents</span>
                    </div>
                    <div class="toc-header-actions">
                        <button id="btn-toc-collapse" class="toc-btn-close" title="Collapse Table of Contents" aria-label="Collapse">✕</button>
                    </div>
                </div>
                <div class="toc-body">
                    <ul class="toc-list">
                        ${headingList.map(h => `
                            <li class="toc-item" data-level="${h.level}">
                                <a class="toc-link" href="#/article/${encodeURIComponent(articleId)}#${encodeURIComponent(h.id)}" data-target-id="${Utils.escapeHtml(h.id)}" title="${Utils.escapeHtml(h.text)}">
                                    ${Utils.escapeHtml(h.text)}
                                </a>
                            </li>
                        `).join('')}
                    </ul>
                </div>
            </div>
        `;

        const pill = tocEl.querySelector('#toc-pill');
        const panel = tocEl.querySelector('#toc-panel');
        const collapseBtn = tocEl.querySelector('#btn-toc-collapse');

        const setCollapsed = (collapsed) => {
            localStorage.setItem('wk_toc_collapsed', collapsed ? 'true' : 'false');
            if (collapsed) {
                panel.classList.add('hidden');
                pill.classList.remove('hidden');
            } else {
                pill.classList.add('hidden');
                panel.classList.remove('hidden');
            }
        };

        if (pill) {
            pill.addEventListener('click', () => setCollapsed(false));
        }
        if (collapseBtn) {
            collapseBtn.addEventListener('click', () => setCollapsed(true));
        }

        // Bind click on ToC links
        const links = tocEl.querySelectorAll('.toc-link');
        links.forEach(link => {
            link.addEventListener('click', (e) => {
                e.preventDefault();
                const targetId = link.getAttribute('data-target-id');
                const hash = `#/article/${encodeURIComponent(articleId)}#${encodeURIComponent(targetId)}`;
                if (window.location.hash !== hash) {
                    history.pushState(null, '', hash);
                }
                this.scrollToAnchor(targetId);

                if (window.innerWidth <= 768) {
                    setCollapsed(true);
                }
            });
        });

        // Initialize scrollspy
        this._initScrollspy(headingList);
    },

    /**
     * Scrollspy to highlight active ToC item on scroll.
     */
    _initScrollspy(headingList) {
        const mainContent = document.getElementById('main-content');
        if (!mainContent || !headingList.length) return;

        const onScroll = Utils.debounce(() => {
            const threshold = 140;
            let activeId = headingList[0].id;

            for (const h of headingList) {
                const rect = h.element.getBoundingClientRect();
                if (rect.top <= threshold) {
                    activeId = h.id;
                } else {
                    break;
                }
            }

            this._updateActiveTocLink(activeId);
        }, 40);

        mainContent.addEventListener('scroll', onScroll, { passive: true });
        this._scrollspyCleanup = () => {
            mainContent.removeEventListener('scroll', onScroll);
        };

        // Run once on init
        setTimeout(onScroll, 100);
    },

    _updateActiveTocLink(targetId) {
        const tocEl = document.getElementById('article-toc');
        if (!tocEl) return;

        const links = tocEl.querySelectorAll('.toc-link');
        links.forEach(link => {
            if (link.getAttribute('data-target-id') === targetId) {
                link.classList.add('active');
                const body = tocEl.querySelector('.toc-body');
                if (body) {
                    const top = link.offsetTop;
                    if (top < body.scrollTop || top > body.scrollTop + body.clientHeight) {
                        body.scrollTo({ top: Math.max(0, top - 30), behavior: 'smooth' });
                    }
                }
            } else {
                link.classList.remove('active');
            }
        });
    },
};

// Global delegated click listener for transclusion collapse/expand
document.addEventListener('click', (e) => {
    if (e.target.closest('.transclusion-jump-btn')) {
        return;
    }
    const header = e.target.closest('.transclusion-header');
    if (header) {
        const box = header.closest('.transclusion-box');
        if (box && !box.classList.contains('placeholder')) {
            box.classList.toggle('collapsed');
            const btn = header.querySelector('.transclusion-collapse-btn');
            if (btn) {
                const isCollapsed = box.classList.contains('collapsed');
                btn.setAttribute('aria-expanded', isCollapsed ? 'false' : 'true');
            }
        }
    }
});
