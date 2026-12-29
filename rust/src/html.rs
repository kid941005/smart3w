use scraper::{ElementRef, Html, Selector};

#[derive(Clone, Copy)]
pub enum Extract {
    Readability,
    Wechat,
}

fn text_len(el: &ElementRef) -> usize {
    el.text().collect::<String>().chars().count()
}

/// 判断内联样式是否显式隐藏元素（display:none / visibility:hidden）。
fn style_hides(style: &str) -> bool {
    let compact: String = style
        .chars()
        .filter(|c| !c.is_whitespace())
        .collect::<String>()
        .to_ascii_lowercase();
    compact.contains("display:none") || compact.contains("visibility:hidden")
}

fn strip_css_comments(css: &str) -> String {
    let mut out = String::with_capacity(css.len());
    let mut rest = css;
    while let Some(start) = rest.find("/*") {
        out.push_str(&rest[..start]);
        let after = &rest[start + 2..];
        match after.find("*/") {
            Some(end) => rest = &after[end + 2..],
            None => return out,
        }
    }
    out.push_str(rest);
    out
}

fn split_css_selectors(prelude: &str) -> Vec<String> {
    let mut selectors = Vec::new();
    let mut current = String::new();
    let mut paren = 0usize;
    let mut bracket = 0usize;
    let mut quote: Option<char> = None;
    for ch in prelude.chars() {
        if let Some(active) = quote {
            current.push(ch);
            if ch == active {
                quote = None;
            }
            continue;
        }
        match ch {
            '"' | '\'' => {
                quote = Some(ch);
                current.push(ch);
            }
            '(' => {
                paren += 1;
                current.push(ch);
            }
            ')' => {
                paren = paren.saturating_sub(1);
                current.push(ch);
            }
            '[' => {
                bracket += 1;
                current.push(ch);
            }
            ']' => {
                bracket = bracket.saturating_sub(1);
                current.push(ch);
            }
            ',' if paren == 0 && bracket == 0 => {
                let selector = current.trim();
                if !selector.is_empty() {
                    selectors.push(selector.to_string());
                }
                current.clear();
            }
            _ => current.push(ch),
        }
    }
    let selector = current.trim();
    if !selector.is_empty() {
        selectors.push(selector.to_string());
    }
    selectors
}

/// 从 <style> 文本中提取会静态隐藏元素的普通规则选择器。
/// 仅支持顶层普通规则（跳过 @media/@keyframes 等 at-rule，避免把打印样式当成屏幕隐藏）；
/// 同一选择器以最后一次声明为准，选择器交由 scraper 解析和匹配。
fn hidden_css_selectors_from_css(css: &str) -> Vec<String> {
    let cleaned = strip_css_comments(css);
    let bytes = cleaned.as_bytes();
    let mut states: Vec<(String, bool)> = Vec::new();
    let mut index = 0usize;
    let mut statement_start = 0usize;
    while index < bytes.len() {
        match bytes[index] {
            b'{' => {
                let prelude = cleaned[statement_start..index].trim();
                let block_start = index + 1;
                let mut depth = 1usize;
                let mut cursor = block_start;
                while cursor < bytes.len() && depth > 0 {
                    match bytes[cursor] {
                        b'{' => depth += 1,
                        b'}' => depth -= 1,
                        _ => {}
                    }
                    cursor += 1;
                }
                let block_end = if depth == 0 { cursor - 1 } else { cursor };
                let declarations = &cleaned[block_start..block_end];
                if !prelude.starts_with('@') {
                    let hides = style_hides(declarations);
                    for selector in split_css_selectors(prelude) {
                        if let Some(existing) = states.iter_mut().find(|(known, _)| *known == selector) {
                            existing.1 = hides;
                        } else {
                            states.push((selector, hides));
                        }
                    }
                }
                index = cursor;
                statement_start = cursor;
            }
            b';' | b'}' => {
                index += 1;
                statement_start = index;
            }
            _ => index += 1,
        }
    }
    states
        .into_iter()
        .filter_map(|(selector, hides)| hides.then_some(selector))
        .collect()
}

fn hidden_css_selectors(doc: &Html) -> Vec<String> {
    let Ok(style_selector) = Selector::parse("style") else {
        return Vec::new();
    };
    let mut selectors = Vec::new();
    for style in doc.select(&style_selector) {
        let css: String = style.text().collect();
        selectors.extend(hidden_css_selectors_from_css(&css));
    }
    selectors
}

/// 不进入 Markdown 的节点：脚本样式等非正文标签，以及 hidden/inert/aria-hidden/内联样式隐藏的子树。
fn is_nonrendered(el: &scraper::node::Element) -> bool {
    if matches!(
        el.name(),
        "script" | "style" | "noscript" | "template" | "svg" | "canvas" | "iframe" | "object" | "embed"
    ) {
        return true;
    }
    el.attrs.iter().any(|(key, value)| match &*key.local {
        "hidden" | "inert" => true,
        "aria-hidden" => value.trim().eq_ignore_ascii_case("true"),
        "style" => style_hides(value),
        _ => false,
    })
}

/// 在选正文根之前剪掉隐藏/非正文子树，避免 html2md 把 display:none 等文字当成正文输出。
fn strip_nonrendered(doc: &mut Html) {
    let hidden_selectors: Vec<Selector> = hidden_css_selectors(doc)
        .into_iter()
        .filter_map(|selector| Selector::parse(&selector).ok())
        .collect();
    let hidden_ids: Vec<_> = doc
        .tree
        .nodes()
        .filter_map(|node| {
            let el = node.value().as_element()?;
            let hidden_self = is_nonrendered(el)
                || hidden_selectors.iter().any(|selector| {
                    ElementRef::wrap(node).is_some_and(|element| selector.matches(&element))
                });
            if !hidden_self {
                return None;
            }
            // 只摘除最外层隐藏节点；嵌套隐藏节点随父节点一起移除。
            let mut ancestor = node.parent();
            while let Some(parent) = ancestor {
                let parent_hidden = matches!(parent.value().as_element(), Some(el) if is_nonrendered(el))
                    || hidden_selectors.iter().any(|selector| {
                        ElementRef::wrap(parent).is_some_and(|element| selector.matches(&element))
                    });
                if parent_hidden {
                    return None;
                }
                ancestor = parent.parent();
            }
            Some(node.id())
        })
        .collect();
    for id in hidden_ids {
        if let Some(mut node) = doc.tree.get_mut(id) {
            node.detach();
        }
    }
}

fn first_of<'a>(doc: &'a Html, selectors: &[&str]) -> Option<ElementRef<'a>> {
    for sel in selectors {
        if let Ok(s) = Selector::parse(sel) {
            if let Some(el) = doc.select(&s).next() {
                return Some(el);
            }
        }
    }
    None
}

fn pick_root<'a>(doc: &'a Html, extract: Extract) -> Option<ElementRef<'a>> {
    match extract {
        Extract::Wechat => first_of(doc, &["#js_content", "div.rich_media_content"]),
        Extract::Readability => {
            if let Some(el) = first_of(doc, &["article", "main", "[role=main]"]) {
                return Some(el);
            }
            if let Ok(s) = Selector::parse("div") {
                let mut best: Option<(usize, ElementRef<'a>)> = None;
                for el in doc.select(&s) {
                    let n = text_len(&el);
                    if best.map(|(bn, _)| n > bn).unwrap_or(true) {
                        best = Some((n, el));
                    }
                }
                if let Some((n, el)) = best {
                    if n > 200 {
                        return Some(el);
                    }
                }
            }
            first_of(doc, &["body"])
        }
    }
}

/// 把懒加载属性提升为普通 src，避免 html2md 生成空图片链接 ![]()。
fn promote_lazy_images(html: &str) -> String {
    let mut out = String::with_capacity(html.len());
    let mut rest = html;
    while let Some(start) = rest.find("<img") {
        out.push_str(&rest[..start]);
        let after = &rest[start..];
        let Some(end) = after.find('>') else {
            out.push_str(after);
            return out;
        };
        let tag = &after[..=end];
        out.push_str(tag);
        if !tag.contains(" src=") {
            for attr in ["data-src=", "data-original="] {
                if let Some(pos) = tag.find(attr) {
                    let value_start = pos + attr.len();
                    let quote = tag.as_bytes().get(value_start).copied().unwrap_or(b'"');
                    if quote == b'"' || quote == b'\'' {
                        if let Some(value_end) = tag[value_start + 1..].find(quote as char) {
                            let value = &tag[value_start + 1..value_start + 1 + value_end];
                            if !value.trim().is_empty() {
                                let insert_at = out.len() - 1;
                                out.insert_str(insert_at, &format!(" src=\"{}\"", value));
                                break;
                            }
                        }
                    }
                }
            }
        }
        rest = &after[end + 1..];
    }
    out.push_str(rest);
    out
}

fn collapse_blank(text: &str) -> String {
    let mut out: Vec<&str> = Vec::new();
    let mut blanks = 0usize;
    for line in text.lines() {
        if line.trim().is_empty() {
            blanks += 1;
        } else {
            if blanks > 0 && !out.is_empty() {
                out.push("");
            }
            blanks = 0;
            out.push(line.trim_end());
        }
    }
    out.join("\n").trim().to_string()
}

/// html2md 对 h1/h2 输出 Setext 下划线；统一转成 ATX #/##，与 Python 候选及既有回归契约一致。
fn normalize_setext_headings(md: &str) -> String {
    let mut out: Vec<String> = Vec::new();
    for line in md.lines() {
        let prefix = match line.trim() {
            "==========" => Some("# "),
            "----------" => Some("## "),
            _ => None,
        };
        if let (Some(prefix), Some(prev)) = (prefix, out.last_mut()) {
            if !prev.trim().is_empty() {
                let heading = prev.trim().to_string();
                *prev = format!("{prefix}{heading}");
                continue;
            }
        }
        out.push(line.to_string());
    }
    out.join("\n")
}

pub fn to_markdown(html: &str, extract: Extract) -> Result<(String, String), String> {
    if html.trim().is_empty() {
        return Err("empty html".to_string());
    }
    let mut doc = Html::parse_document(html);
    strip_nonrendered(&mut doc);
    let title = Selector::parse("title")
        .ok()
        .and_then(|s| doc.select(&s).next())
        .map(|e| e.text().collect::<String>().trim().to_string())
        .unwrap_or_default();

    let inner_html = match pick_root(&doc, extract) {
        Some(el) => el.html(),
        // 即使正文根不可用（例如 body 本身被标为 hidden），也只渲染剪枝后的文档。
        None => doc.html(),
    };

    let inner_html = promote_lazy_images(&inner_html);
    let mut md = html2md::parse_html(&inner_html);
    md = normalize_setext_headings(&collapse_blank(&md));
    if md.is_empty() {
        return Err("empty markdown".to_string());
    }

    if matches!(extract, Extract::Readability) && !title.is_empty() {
        let first = md
            .lines()
            .next()
            .unwrap_or("")
            .trim_start_matches('#')
            .trim()
            .to_string();
        if first != title {
            md = format!("# {}\n\n{}", title, md);
        }
    }
    Ok((md, title))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn drops_hidden_styles_attributes_scripts_and_styles() {
        let html = concat!(
            "<html><head><title>Visibility Notes</title>",
            "<style>.leak{color:red}</style><script>window.SCRIPTLEAK = 'x';</script></head><body>",
            "<main><article><h1>Visible heading</h1><p>Visible body copy.</p>",
            "<p style=\"display: none\">HIDDENINLINELEAK</p>",
            "<div style=\"color:red; VISIBILITY : hidden !important\"><p>NESTEDHIDDENLEAK</p></div>",
            "<p hidden>HIDDENATTRIBUTELEAK</p><p inert>INERTLEAK</p>",
            "<div aria-hidden=\"TRUE\"><p>ARIAHIDDENLEAK</p></div>",
            "<template><p>TEMPLATELEAK</p></template><noscript>NOSCRIPTLEAK</noscript>",
            "<svg><text>SVGLEAK</text></svg>",
            "<p>Second visible paragraph with <a href=\"https://example.com\">a link</a>.</p>",
            "</article></main></body></html>"
        );
        let (md, title) = to_markdown(html, Extract::Readability).expect("markdown output");
        assert_eq!(title, "Visibility Notes");
        assert!(md.contains("# Visible heading"), "{md}");
        assert!(md.contains("Visible body copy."), "{md}");
        assert!(md.contains("Second visible paragraph"), "{md}");
        for marker in [
            "HIDDENINLINELEAK",
            "NESTEDHIDDENLEAK",
            "HIDDENATTRIBUTELEAK",
            "INERTLEAK",
            "ARIAHIDDENLEAK",
            "TEMPLATELEAK",
            "NOSCRIPTLEAK",
            "SVGLEAK",
            "SCRIPTLEAK",
            "color:red",
        ] {
            assert!(!md.contains(marker), "{marker} leaked: {md}");
        }
    }

    #[test]
    fn style_hides_only_explicit_hidden_declarations() {
        assert!(style_hides("display: none"));
        assert!(style_hides("VISIBILITY:hidden !important"));
        assert!(!style_hides("display: block; color: red"));
        assert!(!style_hides("visibility: visible"));
    }

    #[test]
    fn drops_stylesheet_hidden_classes_ids_attributes_and_skips_at_rules() {
        let html = concat!(
            "<html><head><title>CSS Visibility</title><style>",
            "/* .comment-only{display:none} */",
            ".secret, #ad { display: none; }",
            "article .nested { visibility: hidden !important; }",
            "[data-private] { display:none }",
            ".unused-rule { display:none }",
            ".shown { display:block }",
            "@media print { .print-visible { display:none } }",
            "@keyframes fade { from { display:none } to { display:block } }",
            "</style></head><body><main><article><h1>Visible heading</h1><p>Visible body.</p>",
            "<div class=\"secret\"><p>CSSCLASSLEAK</p></div>",
            "<div id=\"ad\"><p>CSSIDLEAK</p></div>",
            "<section><span class=\"nested\">CSSDESCENDANTLEAK</span></section>",
            "<div data-private=\"1\"><p>CSSATTRLEAK</p></div>",
            "<p class=\"shown\">VISIBLEOVERRIDE</p>",
            "<p class=\"print-visible\">PRINTVISIBLE</p>",
            "</article></main></body></html>"
        );
        let (md, title) = to_markdown(html, Extract::Readability).expect("markdown output");
        assert_eq!(title, "CSS Visibility");
        assert!(md.contains("# Visible heading"), "{md}");
        assert!(md.contains("Visible body."), "{md}");
        assert!(md.contains("VISIBLEOVERRIDE"), "{md}");
        assert!(md.contains("PRINTVISIBLE"), "{md}");
        for marker in ["CSSCLASSLEAK", "CSSIDLEAK", "CSSDESCENDANTLEAK", "CSSATTRLEAK", "display:none"] {
            assert!(!md.contains(marker), "{marker} leaked: {md}");
        }
    }

    #[test]
    fn normalizes_setext_headings_without_touching_horizontal_rules() {
        let md = "Title\n==========\n\nSection\n----------\n\nBefore\n\n---\n\nAfter";
        let normalized = normalize_setext_headings(md);
        assert_eq!(normalized, "# Title\n\n## Section\n\nBefore\n\n---\n\nAfter");
    }

    #[test]
    fn hidden_body_never_falls_back_to_raw_html() {
        let html = "<html><head><title>Hidden</title></head><body hidden><p>BODYHIDDENLEAK</p></body></html>";
        let rendered = to_markdown(html, Extract::Readability);
        if let Ok((md, _)) = rendered {
            assert!(!md.contains("BODYHIDDENLEAK"), "{md}");
        }
    }
}
