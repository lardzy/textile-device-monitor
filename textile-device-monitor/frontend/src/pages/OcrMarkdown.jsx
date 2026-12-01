import ReactMarkdown, { defaultUrlTransform } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import 'katex/dist/katex.min.css';
import './ocr-markdown.css';

const text = (value) => ({ type: 'text', value });
const element = (tagName, children, properties = {}) => ({ type: 'element', tagName, properties, children });

function ocrUrlTransform(url, key, node) {
  const prefix = 'data:image/jpeg;base64,';
  // Match the adapter's 128 KiB JPEG thumbnails, only as Markdown image sources.
  if (node.tagName === 'img' && key === 'src' && url.startsWith(prefix)
    && url.length <= prefix.length + 4 * Math.ceil(128 * 1024 / 3)
    && /^\/9j\/[A-Za-z0-9+/]*={0,2}$/.test(url.slice(prefix.length))) return url;
  return defaultUrlTransform(url);
}

function readTable(table) {
  const rows = Array.from(table.rows);
  const fallback = () => element('pre', [text(rows.map((row) => (
    Array.from(row.cells, (cell) => cell.textContent.trim()).join('\t')
  )).join('\n') || table.textContent)]);
  if (!rows.length || rows.length > 500 || table.querySelector('table')) return fallback();

  const occupied = new Set();
  const body = [];
  for (const [r, row] of rows.entries()) {
    const cells = [];
    let column = 0;
    for (const cell of row.cells) {
      while (occupied.has(r * 63 + column) && column < 63) column += 1;
      const rowSpan = Number(cell.getAttribute('rowspan') ?? 1);
      const colSpan = Number(cell.getAttribute('colspan') ?? 1);
      if (!Number.isInteger(rowSpan) || rowSpan < 1 || r + rowSpan > rows.length
        || !Number.isInteger(colSpan) || colSpan < 1 || column + colSpan > 63
        || rows.length * (column + colSpan) > 8000) return fallback();
      for (let y = r; y < r + rowSpan; y += 1) {
        for (let x = column; x < column + colSpan; x += 1) {
          const slot = y * 63 + x;
          if (occupied.has(slot)) return fallback();
          occupied.add(slot);
        }
      }
      cells.push(element(cell.localName, [text(cell.textContent.trim())], { rowSpan, colSpan }));
      column += colSpan;
    }
    body.push(element('tr', cells));
  }
  return element('table', [element('tbody', body)]);
}

// Parse only OCR table fragments in an inert template. Rebuild cells from text and
// numeric spans, never inserting model-supplied attributes, URLs or markup into the page.
function rehypeOcrTables() {
  function transform(node) {
    if (node.type === 'raw' && /<table\b/i.test(node.value)) {
      const template = document.createElement('template');
      template.innerHTML = node.value;
      const fragment = template.content;
      fragment.querySelectorAll('script, style').forEach((el) => el.remove());
      fragment.querySelectorAll('br').forEach((br) => br.replaceWith('\n'));
      const children = [];
      function collect(el) {
        if (el.nodeType === 3) children.push(text(el.textContent));
        else if (el.localName === 'table') children.push(readTable(el));
        else el.childNodes.forEach(collect);
      }
      fragment.childNodes.forEach(collect);
      return element('div', children);
    }
    if (node.children) node.children = node.children.map(transform);
    return node;
  }
  return transform;
}

export default function OcrMarkdown({ children }) {
  return (
    <div className="ocr-markdown">
      <ReactMarkdown urlTransform={ocrUrlTransform} remarkPlugins={[remarkGfm, remarkMath]} rehypePlugins={[rehypeOcrTables, rehypeKatex]}>
        {children}
      </ReactMarkdown>
    </div>
  );
}
