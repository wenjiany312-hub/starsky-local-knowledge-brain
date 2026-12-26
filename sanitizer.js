/**
 * 星空本地知识大脑 · 零外网依赖轻量级 HTML 消毒与安全渲染工具
 * 严格防护 Markdown / 动态文本中的 DOM XSS（拦截 script/iframe/svg/on* 事件与 javascript: 协议）。
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.StarskySanitizer = factory();
  }
})(typeof globalThis !== "undefined" ? globalThis : window, function () {
  "use strict";

  const ALLOWED_TAGS = new Set([
    "P", "BR", "STRONG", "B", "EM", "I", "U", "S", "DEL", "CODE", "PRE",
    "BLOCKQUOTE", "UL", "OL", "LI", "H1", "H2", "H3", "H4", "H5", "H6",
    "HR", "TABLE", "THEAD", "TBODY", "TR", "TH", "TD", "A", "SPAN", "MARK",
    "SUP", "SUB", "DETAILS", "SUMMARY"
  ]);

  const DROP_CONTENT_TAGS = new Set([
    "SCRIPT", "STYLE", "IFRAME", "OBJECT", "EMBED", "SVG", "MATH",
    "NOSCRIPT", "TEMPLATE", "FORM", "INPUT", "TEXTAREA", "SELECT",
    "OPTION", "BUTTON", "LINK", "META", "BASE"
  ]);

  const ALLOWED_ATTRS = {
    A: new Set(["href", "title"]),
    CODE: new Set(["class"]),
    PRE: new Set(["class"]),
    TH: new Set(["colspan", "rowspan", "align"]),
    TD: new Set(["colspan", "rowspan", "align"])
  };

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function sanitizeUrl(rawUrl) {
    if (typeof rawUrl !== "string") return "";
    // 清除控制字符与空白，防止 java\tscript: 绕过
    const cleaned = rawUrl.replace(/[\u0000-\u001f\u007f-\u009f\s]+/g, "");
    if (!cleaned) return "";
    const lower = cleaned.toLowerCase();
    if (
      lower.startsWith("http://") ||
      lower.startsWith("https://") ||
      lower.startsWith("mailto:") ||
      lower.startsWith("#")
    ) {
      return rawUrl.trim();
    }
    return "";
  }

  function _cleanNode(node, doc) {
    const NodeRef = (doc && doc.defaultView && doc.defaultView.Node) || { ELEMENT_NODE: 1, TEXT_NODE: 3 };
    if (node.nodeType === NodeRef.TEXT_NODE) {
      return doc.createTextNode(node.nodeValue || "");
    }
    if (node.nodeType !== NodeRef.ELEMENT_NODE) {
      return null;
    }

    const tag = String(node.tagName || "").toUpperCase();
    if (DROP_CONTENT_TAGS.has(tag)) {
      return null;
    }

    if (!ALLOWED_TAGS.has(tag)) {
      // 不允许的包裹标签：保留安全子文本，丢弃标签本身
      const frag = doc.createDocumentFragment();
      for (let i = 0; i < node.childNodes.length; i++) {
        const cleaned = _cleanNode(node.childNodes[i], doc);
        if (cleaned) frag.appendChild(cleaned);
      }
      return frag;
    }

    const el = doc.createElement(tag.toLowerCase());
    const allowedSet = ALLOWED_ATTRS[tag];
    if (allowedSet && node.attributes) {
      for (let i = 0; i < node.attributes.length; i++) {
        const attr = node.attributes[i];
        const attrName = String(attr.name || "").toLowerCase();
        if (attrName.startsWith("on") || attrName === "style") continue;
        if (!allowedSet.has(attrName)) continue;

        if (attrName === "href") {
          const safeHref = sanitizeUrl(attr.value);
          if (safeHref) {
            el.setAttribute("href", safeHref);
            el.setAttribute("target", "_blank");
            el.setAttribute("rel", "noopener noreferrer");
          }
        } else if (attrName === "class") {
          const safeCls = String(attr.value || "").replace(/[^A-Za-z0-9_\- ]/g, "").trim();
          if (safeCls) el.setAttribute("class", safeCls);
        } else {
          el.setAttribute(attrName, attr.value);
        }
      }
    }

    for (let i = 0; i < node.childNodes.length; i++) {
      const cleanedChild = _cleanNode(node.childNodes[i], doc);
      if (cleanedChild) el.appendChild(cleanedChild);
    }
    return el;
  }

  function sanitizeHtml(dirtyHtml) {
    const input = String(dirtyHtml == null ? "" : dirtyHtml);
    if (!input) return "";

    if (typeof DOMParser !== "undefined" && typeof document !== "undefined") {
      const parser = new DOMParser();
      const parsed = parser.parseFromString(input, "text/html");
      const outWrap = document.createElement("div");
      const bodyNodes = parsed.body ? parsed.body.childNodes : [];
      for (let i = 0; i < bodyNodes.length; i++) {
        const cleaned = _cleanNode(bodyNodes[i], document);
        if (cleaned) outWrap.appendChild(cleaned);
      }
      return outWrap.innerHTML;
    }

    // 非浏览器环境兜底：剥离危险标签与事件属性
    return input
      .replace(/<(script|style|iframe|object|embed|svg|form)[\s\S]*?<\/\1>/gi, "")
      .replace(/<(script|style|iframe|object|embed|svg|form|input|link|meta|base)[^>]*>/gi, "")
      .replace(/\son[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, "")
      .replace(/javascript\s*:/gi, "");
  }

  function preprocessChineseMarkdown(rawText) {
    const text = String(rawText == null ? "" : rawText);
    if (!text || text.indexOf("**") === -1) return text;

    // 1. 保护围栏代码块（含流式尚未闭合的尾部代码块）
    const blocks = [];
    let working = text.replace(/(^|\n)([ \t]*(`{3,}|~{3,})[^\n]*\n[\s\S]*?(?:\n[ \t]*\3[ \t]*(?=\n|$)|$))/g, function (m) {
      const idx = blocks.length;
      blocks.push(m);
      return "\uE000BLK" + idx + "\uE001";
    });

    // 2. 保护行内代码（`...` / ``...``）
    const inlines = [];
    working = working.replace(/(`+)([^`\n]+?)\1/g, function (m) {
      const idx = inlines.length;
      inlines.push(m);
      return "\uE000INL" + idx + "\uE001";
    });

    // 3. 逐行修复 CommonMark 中文标点/冒号紧贴 ** / ***（如 贡献：**12 元 / 单**、**核心结论：**先用）与偶发异常星号
    const lines = working.split("\n");
    for (let i = 0; i < lines.length; i++) {
      let line = lines[i];
      if (!line || line.indexOf("**") === -1) continue;
      if (/^\s*(?:\*\s*){3,}$/.test(line)) continue;

      // 3a. 规范化偶发 4 个以上连续星号（如 ****12 元 / 单**）
      line = line.replace(/\*{4,}(?=[^\s*])/g, "**").replace(/(?<=[^\s*])\*{4,}/g, "**");

      // 3b. 先处理 ***粗斜体***
      line = line.replace(/(?<!\*)\*\*\*((?:(?!\*\*\*).)+?)\*\*\*(?!\*)/g, function (m, inner) {
        if (!inner || !inner.trim() || /^\*+$/.test(inner.trim())) return m;
        return "<strong><em>" + inner + "</em></strong>";
      });

      // 3c. 处理成对 **粗体**（支持 **核心结论：**先用、贡献：**12 元 / 单**、**12 元 / 单** 等，含内部空格与紧贴标点）
      line = line.replace(/(?<!\*)\*\*((?:(?!\*\*).)+?)\*\*(?!\*)/g, function (m, inner) {
        if (!inner || !inner.trim() || /^\*+$/.test(inner.trim())) return m;
        return "<strong>" + inner + "</strong>";
      });

      // 3d. 兼容末尾多打 1 个星号的 **文本*** 形态（避免 (?!\*) 导致整段不加粗）
      line = line.replace(/(?<!\*)\*\*((?:(?!\*\*).)+?)\*\*\*/g, function (m, inner) {
        if (!inner || !inner.trim() || /^\*+$/.test(inner.trim())) return m;
        return "<strong>" + inner + "</strong>*";
      });

      lines[i] = line;
    }
    working = lines.join("\n");

    // 3e. 处理同段落跨单换行包裹的 **...**（不跨空行、不跨列表项/标题）
    working = working.replace(/(?<!\*)\*\*((?:(?!\*\*|\n\s*\n|\n\s*(?:[-*+]\s|\d+\.\s|#)).)+?)\*\*(?!\*)/g, function (m, inner) {
      if (!inner || !inner.trim() || /^\*+$/.test(inner.trim())) return m;
      return "<strong>" + inner + "</strong>";
    });

    // 3f. 兜底清理行尾偶发未闭合的单边 **（如模型输出「广告前贡献：**12 元 / 单」漏写闭合 ** 或多写尾部 **）
    const cleanedLines = working.split("\n");
    for (let i = 0; i < cleanedLines.length; i++) {
      let line = cleanedLines[i];
      if (!line || line.indexOf("**") === -1) continue;
      if (/^\s*(?:\*\s*){3,}$/.test(line)) continue;
      // 冒号后紧跟未闭合的 **值（直至行尾）-> 自动闭合加粗，避免露出原始 **12
      line = line.replace(/([：:]\s*)\*\*([^\n*]{1,80})$/, function (m, sep, val) {
        if (!val || !val.trim()) return m;
        return sep + "<strong>" + val.trim() + "</strong>";
      });
      // 若行内仍残留单个未配对的 ** 前缀（如 **12 元 / 单）且不含其他 **，温和闭合
      const starMatches = line.match(/\*\*/g);
      if (starMatches && starMatches.length === 1) {
        line = line.replace(/(?<!\*)\*\*([^\n*]{1,80})$/, function (m, val) {
          if (!val || !val.trim()) return "";
          return "<strong>" + val.trim() + "</strong>";
        });
        // 若仍有孤立尾部 **（例如 **标题：**12 元 / 单** 产生的第 3 组尾部 **），剥离孤立 **
        line = line.replace(/\*\*(?=\s*(?:$|[\）\)\]。，,；;]))/g, "");
      }
      cleanedLines[i] = line;
    }
    working = cleanedLines.join("\n");

    // 4. 还原行内代码与围栏代码块
    working = working.replace(/\uE000INL(\d+)\uE001/g, function (_, idx) {
      return inlines[Number(idx)] || "";
    });
    working = working.replace(/\uE000BLK(\d+)\uE001/g, function (_, idx) {
      return blocks[Number(idx)] || "";
    });
    return working;
  }

  function renderMarkdownSafe(markdownText, maxCitations) {
    const raw = String(markdownText == null ? "" : markdownText);
    const pre = preprocessChineseMarkdown(raw);
    let parsedHtml = "";
    if (typeof window !== "undefined" && window.marked && typeof window.marked.parse === "function") {
      parsedHtml = window.marked.parse(pre);
    } else {
      parsedHtml = escapeHtml(raw).replace(/\n/g, "<br>");
    }
    let clean = sanitizeHtml(parsedHtml);
    const maxC = Number(maxCitations || 0);
    if (maxC > 0) {
      // 仅在严格消毒后，将行内 [1]..[N] 替换为安全无 inline-onclick 的脚标按钮
      clean = clean.replace(/\[(\d{1,2})\]/g, function (match, numStr) {
        const n = parseInt(numStr, 10);
        if (n >= 1 && n <= maxC) {
          return '<button type="button" class="cite-chip" data-cite-index="' + n + '">[' + n + "]</button>";
        }
        return match;
      });
    }
    return clean;
  }

  function renderHighlightedFragment(text, terms) {
    const str = String(text == null ? "" : text);
    const doc = document;
    const frag = doc.createDocumentFragment();
    const cleanTerms = Array.isArray(terms)
      ? terms.map(function (t) { return String(t || "").trim(); }).filter(Boolean)
      : [];

    if (!cleanTerms.length) {
      frag.appendChild(doc.createTextNode(str));
      return frag;
    }

    const escaped = cleanTerms
      .sort(function (a, b) { return b.length - a.length; })
      .map(function (t) { return t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); });

    let regex;
    try {
      regex = new RegExp("(" + escaped.join("|") + ")", "gi");
    } catch (_) {
      frag.appendChild(doc.createTextNode(str));
      return frag;
    }

    let lastIndex = 0;
    let match;
    while ((match = regex.exec(str)) !== null) {
      if (match.index > lastIndex) {
        frag.appendChild(doc.createTextNode(str.slice(lastIndex, match.index)));
      }
      const mark = doc.createElement("mark");
      mark.className = "hl-match";
      mark.textContent = match[0];
      frag.appendChild(mark);
      lastIndex = regex.lastIndex;
      if (match[0].length === 0) regex.lastIndex++;
    }
    if (lastIndex < str.length) {
      frag.appendChild(doc.createTextNode(str.slice(lastIndex)));
    }
    return frag;
  }

  return {
    escapeHtml: escapeHtml,
    sanitizeUrl: sanitizeUrl,
    sanitizeHtml: sanitizeHtml,
    preprocessChineseMarkdown: preprocessChineseMarkdown,
    renderMarkdownSafe: renderMarkdownSafe,
    renderHighlightedFragment: renderHighlightedFragment
  };
});
