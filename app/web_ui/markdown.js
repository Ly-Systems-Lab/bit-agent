/* 比特 Web 控制台 · Markdown + KaTeX 渲染（仅前端、本地离线）。
 *
 * 设计口径：
 *   · 原始 HTML 一律禁用（markdown-it html:false），模型输出不直接变成标签。
 *   · 链接只允许 http(s)；点击由 app.js 交给系统浏览器，不在 WebView 内跳转。
 *   · 数学公式在强调 / 转义规则之前识别成独立 token，避免 `x_0`、`*` 被 Markdown 吃掉。
 *   · KaTeX 未加载时先输出转义后的原文占位，由 app.js 懒加载后再整体重渲染。
 *   · 不依赖构建链：浏览器全局使用 window.markdownit / window.katex；Node 单测可注入。
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.BitMarkdown = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  function isSpace(ch) {
    return ch === " " || ch === "\t" || ch === "\n" || ch === "\r";
  }

  function mathPlugin(md, getKatex, onMath) {
    function renderMath(tex, display) {
      var katex = null;
      try { katex = getKatex && getKatex(); } catch (e) { katex = null; }
      if (!katex || typeof katex.renderToString !== "function") {
        if (onMath) onMath();
        var raw = md.utils.escapeHtml(tex || "");
        if (display) {
          return '<div class="math-block"><span class="math-fallback">' + raw +
            "</span></div>";
        }
        return '<span class="math-fallback">' + raw + "</span>";
      }
      try {
        return katex.renderToString(String(tex || ""), {
          displayMode: !!display,
          throwOnError: false,
          strict: "ignore",
          trust: false,
          maxExpand: 1000
        });
      } catch (e) {
        var alt = md.utils.escapeHtml(tex || "");
        return '<code class="math-error">' + alt + "</code>";
      }
    }

    function mathBlock(state, startLine, endLine, silent) {
      var pos = state.bMarks[startLine] + state.tShift[startLine];
      var max = state.eMarks[startLine];
      if (state.sCount[startLine] - state.blkIndent >= 4) return false;
      var first = state.src.slice(pos, max);
      var open;
      var close;
      if (first.slice(0, 2) === "$$") {
        open = "$$";
        close = "$$";
      } else if (first.slice(0, 2) === "\\[") {
        open = "\\[";
        close = "\\]";
      } else {
        return false;
      }
      var rest = first.slice(2);
      var content = "";
      var nextLine = startLine;
      var idx = rest.indexOf(close);
      if (idx >= 0) {
        if (rest.slice(idx + close.length).trim() !== "") return false;
        content = rest.slice(0, idx);
      } else {
        var lines = [rest];
        var found = false;
        var limit = Math.min(endLine, startLine + 500);
        for (var line = startLine + 1; line < limit; line++) {
          var lstart = state.bMarks[line] + state.tShift[line];
          var lend = state.eMarks[line];
          var text = state.src.slice(lstart, lend);
          var cidx = text.indexOf(close);
          if (cidx >= 0 && text.slice(cidx + close.length).trim() === "") {
            lines.push(text.slice(0, cidx));
            content = lines.join("\n");
            nextLine = line;
            found = true;
            break;
          }
          lines.push(text);
        }
        if (!found) return false;
      }
      if (!content.trim()) return false;
      if (silent) {
        state.line = nextLine + 1;
        return true;
      }
      var token = state.push("math_block", "math", 0);
      token.block = true;
      token.content = content.trim();
      token.markup = open;
      token.map = [startLine, nextLine + 1];
      state.line = nextLine + 1;
      return true;
    }

    function mathInline(state, silent) {
      var src = state.src;
      var pos = state.pos;
      var max = state.posMax;
      var ch = src.charCodeAt(pos);
      var i;
      var end;
      var tex;

      // $...$ 与 $$...$$（行内出现时）
      if (ch === 0x24) {
        var display = src.charCodeAt(pos + 1) === 0x24;
        var start = pos + (display ? 2 : 1);
        if (start >= max) return false;
        if (!display && isSpace(src.charAt(start))) return false;
        // 金额防误判：`$5 和 ...` / `$10` 这类“纯数字 + 空白”开头不当作行内公式。
        if (!display &&
            /^[0-9]+(?:[.,][0-9]+)?(?:\s|$)/.test(
              src.slice(start, Math.min(max, start + 32)))) {
          return false;
        }
        if (display) {
          var closeAt = src.indexOf("$$", start);
          if (closeAt < 0 || closeAt + 2 > max) return false;
          tex = src.slice(start, closeAt);
          if (!tex.trim()) return false;
          end = closeAt + 2;
          if (silent) return true;
          var td = state.push("math_inline_display", "math", 0);
          td.markup = "$$";
          td.content = tex.trim();
          state.pos = end;
          return true;
        }
        var found = -1;
        i = start;
        while (i < max) {
          var c = src.charAt(i);
          if (c === "\n" || c === "\r") break;
          if (c === "\\") {
            i += 2;
            continue;
          }
          if (c === "$") {
            var prev = i > start ? src.charAt(i - 1) : "";
            var next = i + 1 < max ? src.charAt(i + 1) : "";
            var prevSpace = isSpace(prev);
            var nextDigit = next >= "0" && next <= "9";
            if (!prevSpace && !nextDigit) {
              found = i;
              break;
            }
          }
          i += 1;
        }
        if (found < 0) return false;
        tex = src.slice(start, found);
        if (!tex.trim()) return false;
        if (silent) return true;
        var ti = state.push("math_inline", "math", 0);
        ti.markup = "$";
        ti.content = tex.trim();
        state.pos = found + 1;
        return true;
      }

      // \(...\) 行内公式；\[...\] 作为块级公式兜底（出现在行内时）
      if (ch === 0x5c) {
        var nextCh = src.charAt(pos + 1);
        var isParen = nextCh === "(";
        var isBracket = nextCh === "[";
        if (!isParen && !isBracket) return false;
        var closeStr = isParen ? "\\)" : "\\]";
        var closePos = src.indexOf(closeStr, pos + 2);
        if (closePos < 0 || closePos + 2 > max) return false;
        tex = src.slice(pos + 2, closePos);
        if (!tex.trim()) return false;
        if (silent) return true;
        var tb = state.push(isParen ? "math_inline" : "math_inline_display", "math", 0);
        tb.markup = isParen ? "\\(" : "\\[";
        tb.content = tex.trim();
        state.pos = closePos + 2;
        return true;
      }
      return false;
    }

    md.block.ruler.before("fence", "math_block", mathBlock, {
      alt: ["paragraph", "reference", "blockquote", "list"]
    });
    md.inline.ruler.before("escape", "math_inline", mathInline);
    md.renderer.rules.math_inline = function (tokens, idx) {
      return renderMath(tokens[idx].content, false);
    };
    md.renderer.rules.math_inline_display = function (tokens, idx) {
      return renderMath(tokens[idx].content, true);
    };
    md.renderer.rules.math_block = function (tokens, idx) {
      return renderMath(tokens[idx].content, true) + "\n";
    };
  }

  function create(options) {
    options = options || {};
    var markdownit = options.markdownit;
    if (typeof markdownit !== "function") {
      throw new Error("markdownit is required");
    }
    var getKatex = options.getKatex || function () { return null; };
    var onMath = options.onMath || function () {};
    var pendingMath = false;

    var md = markdownit({
      html: false,
      breaks: true,
      linkify: true,
      typographer: false
    });
    md.validateLink = function (url) {
      return /^https?:\/\//i.test(String(url || "").trim());
    };
    var defaultLinkOpen = md.renderer.rules.link_open ||
      function (tokens, idx, opts, env, self) {
        return self.renderToken(tokens, idx, opts);
      };
    md.renderer.rules.link_open = function (tokens, idx, opts, env, self) {
      tokens[idx].attrSet("rel", "noopener noreferrer");
      return defaultLinkOpen(tokens, idx, opts, env, self);
    };
    md.renderer.rules.image = function (tokens, idx, opts, env, self) {
      // 不自动加载模型输出里的远程图片（防隐私探测 / 离线破图），退化成链接文本。
      var token = tokens[idx];
      var src = token.attrGet("src") || "";
      var alt = self.renderInlineAsText(token.children || [], opts, env);
      if (!/^https?:\/\//i.test(src)) return md.utils.escapeHtml(alt || src);
      return '<a href="' + md.utils.escapeHtml(src) +
        '" rel="noopener noreferrer">' + md.utils.escapeHtml(alt || src) + "</a>";
    };
    mathPlugin(md, getKatex, function () {
      pendingMath = true;
      onMath();
    });

    return {
      render: function (text) {
        pendingMath = false;
        var html = md.render(String(text == null ? "" : text));
        return { html: html, mathPending: pendingMath };
      }
    };
  }

  return { create: create };
});
