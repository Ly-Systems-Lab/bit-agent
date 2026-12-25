/* 离线单测：Web 前端 Markdown + KaTeX 渲染器（不联网、不开服务）。
 * 用法： node tools/test_markdown.js
 */
"use strict";

var assert = require("assert");
var path = require("path");
var root = path.join(__dirname, "..", "app", "web_ui");
var markdownit = require(path.join(root, "vendor", "markdown-it.min.js"));
var katex = require(path.join(root, "vendor", "katex", "katex.min.js"));
var BitMarkdown = require(path.join(root, "markdown.js"));

var failures = 0;
function check(name, fn) {
  try {
    fn();
    console.log("  ok " + name);
  } catch (err) {
    failures += 1;
    console.log("  FAIL " + name + " :: " + (err && err.message));
  }
}

var renderer = BitMarkdown.create({
  markdownit: markdownit,
  getKatex: function () { return katex; }
});

check("Markdown 粗体 / 列表 / 表格 / 代码块", function () {
  var out = renderer.render(
    "**题目**：选 (C)\n\n- A\n- B\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```py\nprint(1)\n```"
  ).html;
  assert.ok(out.indexOf("<strong>题目</strong>") >= 0);
  assert.ok(out.indexOf("<ul>") >= 0 && out.indexOf("<table>") >= 0);
  assert.ok(out.indexOf('class="language-py"') >= 0);
});

check("行内 $...$ / 块级 $$...$$ 渲染为 KaTeX", function () {
  var out = renderer.render(
    "**思路**：$y'' + y' - e^{\\sin x} = 0$，且 $f'(x_0)=0$。\n\n$$f''(x_0) = e^{\\sin x_0} > 0$$"
  ).html;
  assert.ok(out.indexOf("katex-html") >= 0);
  assert.ok(out.indexOf("katex-display") >= 0);
  assert.ok(out.indexOf("$f'(x_0)=0$") < 0, "公式定界符不应原样露出");
  assert.ok(out.indexOf("<em>") < 0, "下划线不应被当成斜体");
});

check("\\(...\\) 与 \\[...\\] 也能渲染", function () {
  var out = renderer.render("行内 \\(a_1+b_2\\)\n\n\\[\n\\sum_{i=1}^n i\n\\]\n").html;
  assert.ok((out.match(/class="katex"/g) || []).length >= 2);
});

check("代码里的 $ 和 $$ 不被当成公式", function () {
  var out = renderer.render("`$x_0$` 和 ``$$not math$$``").html;
  assert.ok(out.indexOf("<code>$x_0$</code>") >= 0);
  assert.ok(out.indexOf("katex") < 0);
});

check("金额 $5 / $10 不误判，后面的 $x+1$ 正常渲染", function () {
  var out = renderer.render("价格 $5 和 $10 不是公式，但 $x+1$ 是。").html;
  assert.ok(out.indexOf("$5 和 $10") >= 0);
  assert.strictEqual((out.match(/class="katex"/g) || []).length, 1);
});

check("原始 HTML 被转义，javascript: 链接不生成", function () {
  var out = renderer.render(
    "<img src=x onerror=alert(1)> [bad](javascript:alert(1))"
  ).html;
  assert.ok(out.indexOf("<img") < 0);
  assert.ok(out.indexOf('href="javascript:') < 0);
});

check("安全链接保留且补 rel；远程图片不自动 <img>", function () {
  var out = renderer.render(
    "[ok](https://example.com/a_b?x=1&y=2) ![pic](https://evil.example/x.png)"
  ).html;
  assert.ok(out.indexOf('href="https://example.com/a_b?x=1&amp;y=2"') >= 0);
  assert.ok(out.indexOf('rel="noopener noreferrer"') >= 0);
  assert.ok(out.indexOf("<img") < 0);
});

check("KaTeX trust:false 拦住 \\href{javascript:}", function () {
  var out = renderer.render("$\\href{javascript:alert(1)}{x}$").html;
  assert.ok(out.indexOf('href="javascript:') < 0);
});

check("KaTeX 未加载时给出占位并触发 onMath", function () {
  var asked = 0;
  var r2 = BitMarkdown.create({
    markdownit: markdownit,
    getKatex: function () { return null; },
    onMath: function () { asked += 1; }
  });
  var res = r2.render("公式 $x^2$");
  assert.strictEqual(res.mathPending, true);
  assert.ok(asked >= 1);
  assert.ok(res.html.indexOf("math-fallback") >= 0);
});

if (failures) {
  console.log("FAILED: " + failures);
  process.exit(1);
}
console.log("全部通过");
