use std::io::{Cursor, Read, Seek};

use calamine::{Data, DataType, Reader, Xlsx};

use crate::limits;

fn fmt_float(f: f64) -> String {
    if f.is_finite() && f.fract() == 0.0 && f.abs() < 1e15 {
        format!("{}", f as i64)
    } else {
        format!("{}", f)
    }
}

fn cell_str(d: &Data) -> String {
    match d {
        Data::Empty => String::new(),
        // 与 Python/openpyxl 语义保持一致：保留字符串原样，不做 trim
        Data::String(s) => s.clone(),
        Data::Float(f) => fmt_float(*f),
        Data::Int(i) => i.to_string(),
        Data::Bool(b) => {
            if *b {
                "True".to_string()
            } else {
                "False".to_string()
            }
        }
        Data::DateTime(dt) => match dt.as_datetime() {
            // 与 Python/openpyxl 的 str(datetime) 对齐：始终输出完整日期时间
            Some(value) => value.format("%Y-%m-%d %H:%M:%S").to_string(),
            // 无 dates feature 或非法日期时回退到序列号，避免输出 Debug 内部结构
            None => fmt_float(dt.as_f64()),
        },
        Data::DateTimeIso(s) => s.clone(),
        Data::DurationIso(s) => s.clone(),
        Data::Error(err) => format!("{:?}", err),
    }
}

fn escape_cell(value: String) -> String {
    value.replace('|', "\\|").replace('\n', "<br>")
}

fn render_rows(mut rows: Vec<Vec<String>>) -> Option<String> {
    if rows.is_empty() {
        return None;
    }
    let width = rows.iter().map(|r| r.len()).max().unwrap_or(0);
    if width == 0 {
        return None;
    }
    for r in &mut rows {
        while r.len() < width {
            r.push(String::new());
        }
    }
    let mut lines: Vec<String> = Vec::new();
    lines.push(format!("| {} |", rows[0].join(" | ")));
    lines.push(format!("| {} |", vec!["---"; width].join(" | ")));
    for r in &rows[1..] {
        lines.push(format!("| {} |", r.join(" | ")));
    }
    Some(lines.join("\n"))
}

/// 在 calamine 把稀疏单元格展开为稠密 Range 之前，先流式扫描实际非空单元格的
/// 最小/最大行列跨度并套用表格上限。不能信任 worksheet 的 `<dimension>` 声明：
/// 它可能被伪造或缺失，而 Range::from_sparse 会按实际坐标跨度一次性分配内存。
fn preflight_xlsx_limits<R: Read + Seek>(wb: &mut Xlsx<R>) -> Result<(), String> {
    let names: Vec<String> = wb.sheet_names().to_vec();
    let max_rows = limits::max_table_rows();
    let max_cols = limits::max_table_columns();
    let max_cells = limits::max_table_cells();
    for name in &names {
        let mut reader = match wb.worksheet_cells_reader(name) {
            Ok(reader) => reader,
            // 非工作表（如图表页）在 worksheet_range 中也会被跳过。
            Err(_) => continue,
        };
        let mut bounds: Option<(usize, usize, usize, usize)> = None;
        loop {
            match reader.next_cell() {
                Ok(Some(cell)) => {
                    if cell.get_value().is_empty() {
                        continue;
                    }
                    let (pos_row, pos_col) = cell.get_position();
                    let row = pos_row as usize + 1;
                    let col = pos_col as usize + 1;
                    let (min_row, max_row, min_col, max_col) = match bounds {
                        Some((min_row, max_row, min_col, max_col)) => (
                            min_row.min(row),
                            max_row.max(row),
                            min_col.min(col),
                            max_col.max(col),
                        ),
                        None => (row, row, col, col),
                    };
                    let span_rows = max_row - min_row + 1;
                    let span_cols = max_col - min_col + 1;
                    if span_rows > max_rows
                        || span_cols > max_cols
                        || span_rows.saturating_mul(span_cols) > max_cells
                    {
                        return Err(format!(
                            "xlsx table too large: {name} ({span_rows} rows x {span_cols} cols)"
                        ));
                    }
                    bounds = Some((min_row, max_row, min_col, max_col));
                }
                Ok(None) => break,
                // 解析错误留给后续 worksheet_range 按既有语义跳过该表。
                Err(_) => break,
            }
        }
    }
    Ok(())
}

pub fn xlsx_to_markdown(data: &[u8]) -> Result<(String, Vec<String>), String> {
    if data.is_empty() {
        return Err("empty xlsx bytes".to_string());
    }
    let mut wb = Xlsx::new(Cursor::new(data.to_vec()))
        .map_err(|e| format!("xlsx open: {e}"))?;
    preflight_xlsx_limits(&mut wb)?;
    let names: Vec<String> = wb.sheet_names().iter().map(|s| s.to_string()).collect();
    let mut blocks: Vec<String> = Vec::new();
    let mut used: Vec<String> = Vec::new();
    let max_text = limits::max_text_bytes();
    let max_rows = limits::max_table_rows();
    let max_cols = limits::max_table_columns();
    let max_cells = limits::max_table_cells();
    let mut total_bytes = 0usize;
    for name in &names {
        let range = match wb.worksheet_range(name) {
            Ok(r) => r,
            Err(_) => continue,
        };
        let (range_rows, range_cols) = range.get_size();
        if range_rows > max_rows || range_cols > max_cols || range_rows.saturating_mul(range_cols) > max_cells {
            return Err(format!(
                "xlsx sheet too large: {name} ({range_rows} rows x {range_cols} cols)"
            ));
        }
        let mut rows: Vec<Vec<String>> = Vec::new();
        let mut cell_count = 0usize;
        for row in range.rows() {
            let mut values: Vec<String> = row.iter().map(cell_str).collect();
            while values.last().map(|v| v.is_empty()).unwrap_or(false) {
                values.pop();
            }
            if values.iter().any(|v| !v.is_empty()) {
                cell_count = cell_count.saturating_add(values.len());
                if cell_count > max_cells {
                    return Err(format!("xlsx sheet too many cells: {name}"));
                }
                rows.push(values.into_iter().map(escape_cell).collect());
            }
        }
        if let Some(table) = render_rows(rows) {
            total_bytes = total_bytes.saturating_add(table.len());
            if total_bytes > max_text {
                return Err(format!("xlsx markdown exceeds {max_text} bytes"));
            }
            blocks.push(format!("## {}\n\n{}", name, table));
            used.push(name.clone());
        }
    }
    if blocks.is_empty() {
        return Err("xlsx: no data".to_string());
    }
    Ok((blocks.join("\n\n"), used))
}

pub fn csv_to_markdown(data: &[u8]) -> Result<(String, usize), String> {
    if data.is_empty() {
        return Err("empty csv bytes".to_string());
    }
    let max_rows = limits::max_table_rows();
    let max_cols = limits::max_table_columns();
    let max_cells = limits::max_table_cells();
    let max_text = limits::max_text_bytes();
    let mut rdr = csv::ReaderBuilder::new()
        .has_headers(false)
        .flexible(true)
        .from_reader(data);
    let mut rows: Vec<Vec<String>> = Vec::new();
    let mut cell_count = 0usize;
    for rec in rdr.records() {
        let rec = rec.map_err(|e| format!("csv parse: {e}"))?;
        if rows.len() >= max_rows {
            return Err(format!("csv exceeds {max_rows} rows"));
        }
        if rec.len() > max_cols {
            return Err(format!("csv exceeds {max_cols} columns"));
        }
        let vals: Vec<String> = rec
            .iter()
            .map(|v| escape_cell(v.trim_start_matches('\u{feff}').to_string()))
            .collect();
        if vals.iter().any(|v| !v.is_empty()) {
            cell_count = cell_count.saturating_add(vals.len());
            if cell_count > max_cells {
                return Err(format!("csv exceeds {max_cells} cells"));
            }
            rows.push(vals);
        }
    }
    let data_rows = rows.len().saturating_sub(1);
    match render_rows(rows) {
        Some(table) => {
            if table.len() > max_text {
                return Err(format!("csv markdown exceeds {max_text} bytes"));
            }
            Ok((table, data_rows))
        }
        None => Err("csv: empty".to_string()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use zip::write::SimpleFileOptions;

    fn minimal_xlsx(sheet_xml: &str) -> Vec<u8> {
        let mut writer = zip::ZipWriter::new(Cursor::new(Vec::new()));
        let files: [(&str, &str); 5] = [
            (
                "[Content_Types].xml",
                r#"<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>"#,
            ),
            (
                "_rels/.rels",
                r#"<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>"#,
            ),
            (
                "xl/workbook.xml",
                r#"<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets></workbook>"#,
            ),
            (
                "xl/_rels/workbook.xml.rels",
                r#"<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>"#,
            ),
            ("xl/worksheets/sheet1.xml", sheet_xml),
        ];
        for (name, content) in files {
            writer.start_file(name, SimpleFileOptions::default()).unwrap();
            writer.write_all(content.as_bytes()).unwrap();
        }
        writer.finish().unwrap().into_inner()
    }

    #[test]
    fn converts_small_xlsx() {
        let xml = r#"<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Name</t></is></c><c r="B1" t="inlineStr"><is><t>Value</t></is></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>alpha</t></is></c><c r="B2"><v>42</v></c></row></sheetData></worksheet>"#;
        let (md, sheets) = xlsx_to_markdown(&minimal_xlsx(xml)).unwrap();
        assert_eq!(sheets, vec!["Data"]);
        assert!(md.contains("## Data"));
        assert!(md.contains("| Name | Value |"));
        assert!(md.contains("| alpha | 42 |"));
    }

    #[test]
    fn rejects_sparse_sheet_before_dense_allocation() {
        // 伪造的 dimension 声明只有 A1，实际远端单元格 XFD1048576 若被稠密展开约需数百 GB。
        let xml = r#"<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><dimension ref="A1:A1"/><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>x</t></is></c></row><row r="1048576"><c r="XFD1048576" t="inlineStr"><is><t>y</t></is></c></row></sheetData></worksheet>"#;
        let err = xlsx_to_markdown(&minimal_xlsx(xml)).unwrap_err();
        assert!(err.starts_with("xlsx table too large:"), "{err}");
    }

    #[test]
    fn formats_numbers_and_booleans_without_trimming_strings() {
        assert_eq!(fmt_float(3.0), "3");
        assert_eq!(fmt_float(3.5), "3.5");
        assert_eq!(cell_str(&Data::Bool(true)), "True");
        assert_eq!(cell_str(&Data::Bool(false)), "False");
        assert_eq!(cell_str(&Data::String("  hi  ".to_string())), "  hi  ");
    }

    #[test]
    fn renders_small_csv_as_markdown() {
        let (table, rows) = csv_to_markdown(b"a,b\n1,2\n").unwrap();
        assert_eq!(rows, 1);
        assert!(table.contains("| a | b |"));
        assert!(table.contains("| 1 | 2 |"));
    }
}
