import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input, Modal, Select, Space, Tag } from 'antd';
import { ArrowDownOutlined, ArrowUpOutlined, CheckOutlined, EditOutlined } from '@ant-design/icons';
import OcrMarkdown from '../OcrMarkdown';
import { isBox, keyOf, labels } from './workbench';
import { Crop } from './SourceView';

export function readCells(content) {
  if (!/<table\b/i.test(content)) return null;
  const temp = document.createElement('template');
  temp.innerHTML = content;
  const table = temp.content.querySelector('table');
  if (!table || table.querySelector('table') || table.rows.length > 500) return null;
  table.querySelectorAll('style,script').forEach((el) => el.remove());
  table.querySelectorAll('br').forEach((el) => el.replaceWith('\n'));
  const cells = Array.from(table.rows, (row) =>
    Array.from(row.cells, (cell) => ({
      text: cell.textContent,
      tag: cell.localName,
      rowSpan: cell.rowSpan || 1,
      colSpan: cell.colSpan || 1,
    })),
  );
  return cells.flat().length > 8000 ? null : cells;
}
export function writeCells(rows) {
  const table = document.createElement('table');
  const body = document.createElement('tbody');
  table.append(body);
  rows.forEach((row) => {
    const tr = document.createElement('tr');
    body.append(tr);
    row.forEach((c) => {
      const td = document.createElement(c.tag === 'th' ? 'th' : 'td');
      if (c.rowSpan > 1) td.rowSpan = c.rowSpan;
      if (c.colSpan > 1) td.colSpan = c.colSpan;
      c.text.split('\n').forEach((line, n) => {
        if (n) td.append(document.createElement('br'));
        td.append(document.createTextNode(line));
      });
      tr.append(td);
    });
  });
  return table.outerHTML;
}
function Editor({ block, open, close, save, busy, conflict }) {
  const [content, setContent] = useState('');
  const [cells, setCells] = useState(null);
  const [label, setLabel] = useState('text');
  useEffect(() => {
    if (open && block) {
      setContent(block.content || '');
      setCells(block.label === 'table' ? readCells(block.content || '') : null);
      setLabel(block.label || 'text');
    }
  }, [open, block]);
  const values = [
    ...new Set(
      [
        block?.label,
        'text',
        'doc_title',
        'paragraph_title',
        'table',
        'formula',
        'chart',
        'seal',
        'image',
        'figure_title',
      ].filter(Boolean),
    ),
  ];
  return (
    <Modal
      title="编辑识别块"
      open={open}
      onCancel={close}
      okText="保存修订"
      cancelText="取消"
      confirmLoading={busy}
      okButtonProps={{ disabled: conflict }}
      onOk={async () => {
        if (await save({ ...block, label, content: cells ? writeCells(cells) : content })) close();
      }}
      width={760}
    >
      <div className="ocr-edit">
        {conflict && (
          <Alert
            type="warning"
            message="其他窗口已保存新修订。可先复制这里的改动，然后关闭编辑并载入最新修订。"
          />
        )}
        <label>
          区域类型{' '}
          <Select
            value={label}
            onChange={setLabel}
            options={values.map((v) => ({ value: v, label: labels[v] || v }))}
          />
        </label>
        {cells ? (
          <div className="ocr-cell-scroll">
            <table className="ocr-cell-table">
              <tbody>
                {cells.map((row, r) => (
                  <tr key={r}>
                    {row.map((cell, c) => (
                      <td key={c} colSpan={cell.colSpan} rowSpan={cell.rowSpan}>
                        <Input.TextArea
                          aria-label={`第${r + 1}行 第${c + 1}格`}
                          value={cell.text}
                          autoSize={{ minRows: 1, maxRows: 5 }}
                          onChange={(e) =>
                            setCells((prev) =>
                              prev.map((line, i) =>
                                i !== r
                                  ? line
                                  : line.map((v, j) => (j === c ? { ...v, text: e.target.value } : v)),
                              ),
                            )
                          }
                        />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Input.TextArea
            aria-label="识别块内容"
            value={content}
            onChange={(e) => setContent(e.target.value)}
            autoSize={{ minRows: 6, maxRows: 22 }}
          />
        )}
      </div>
    </Modal>
  );
}
const math = (value) => (/^\s*\$/.test(value) ? value : `$$\n${value}\n$$`);
function ChartData({ content }) {
  // The model's delimited chart data often lacks the separator line required by Markdown tables.
  if (/<table\b/i.test(content)) return <OcrMarkdown>{content}</OcrMarkdown>;
  const lines = content
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  // A lone leading pipe on the first row is an empty axis header, not an outer border.
  const leftBorder = lines.every((line) => line.startsWith('|'));
  const rightBorder = lines.every((line) => line.endsWith('|'));
  const rows = lines.map((line) =>
    line
      .slice(leftBorder ? 1 : 0, rightBorder ? -1 : undefined)
      .split('|')
      .map((cell) => cell.trim()),
  );
  const eligible =
    rows.length >= 2 && rows[0].length > 1 && rows.every((row) => row.length === rows[0].length);
  if (!eligible) return <pre className="ocr-chart-text">{content}</pre>;
  const [header, ...body] = rows.filter((row) => !row.every((cell) => /^:?-{3,}:?$/.test(cell)));
  if (!header) return null;
  return (
    <div className="ocr-chart-scroll">
      <table className="ocr-chart-data" aria-label="图表数据">
        <thead>
          <tr>
            {header.map((cell, i) => (
              <th key={i} scope="col">
                {cell}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {body.map((row, i) => (
            <tr key={i}>
              {row.map((cell, j) => (
                <td key={j}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
export function BlockContent({ block, url, data, showCrop = false }) {
  const label = block.label;
  const content = block.content || '';
  const imageBlock = ['image', 'figure', 'chart', 'seal', 'stamp'].includes(label);
  return (
    <>
      {(imageBlock || showCrop) && isBox(block.bbox_2d) && (
        <Crop url={url} data={data} box={block.bbox_2d} />
      )}
      {label === 'chart' && content ? (
        <ChartData content={content} />
      ) : label?.includes('formula') && content ? (
        <>
          <OcrMarkdown>{math(content)}</OcrMarkdown>
          <details>
            <summary>LaTeX 原文</summary>
            <pre>{content}</pre>
          </details>
        </>
      ) : (
        <OcrMarkdown>{content || (imageBlock ? '' : '（未识别出文字）')}</OcrMarkdown>
      )}
      {label === 'chart' && block.chart_data && (
        <pre>
          {typeof block.chart_data === 'string'
            ? block.chart_data
            : JSON.stringify(block.chart_data, null, 2)}
        </pre>
      )}
      {block.rec_texts && !content && <p>{block.rec_texts.join(' ')}</p>}
    </>
  );
}
export default function Blocks({
  blocks,
  active,
  select,
  url,
  data,
  editable,
  busy,
  saveBlocks,
  onShowSource,
  onRegion,
  candidate,
  wholePage,
  adopt,
  dismiss,
  roi,
  caps,
  regionBusy,
  sourceMatches,
  visible,
  conflict,
}) {
  const [filter, setFilter] = useState('all');
  const [edit, setEdit] = useState(null);
  const [mode, setMode] = useState('ocr');
  const [showCrop, setShowCrop] = useState(false);
  const list = useRef(null);
  const selected = blocks.find((b) => keyOf(b) === active);
  const entries = blocks.filter(
    (b) => filter === 'all' || (filter === 'unchecked' ? !b.reviewed : b.label === filter),
  );
  const types = [...new Set(blocks.map((b) => b.label).filter(Boolean))];
  const modes = {
    ocr: '文字',
    table: '表格',
    formula: '公式',
    chart: '图表',
    seal: '印章',
    spotting: '精确文字定位',
  };
  const availableModes = Object.entries(modes).filter(([key]) => caps[key]);
  useEffect(() => {
    if (!selected) return;
    if (filter !== 'all' && !(filter === 'unchecked' ? !selected.reviewed : selected.label === filter))
      setFilter('all');
  }, [active]);
  useEffect(() => {
    const node = [...(list.current?.querySelectorAll('[data-block]') || [])].find(
      (el) => el.dataset.block === active,
    );
    if (!node || !list.current) return;
    const a = node.getBoundingClientRect(),
      b = list.current.getBoundingClientRect();
    if (a.top < b.top || a.top > b.bottom - 40) list.current.scrollTop += a.top - b.top - 8;
  }, [active, filter, visible]);
  function changePosition(offset) {
    const i = blocks.findIndex((b) => keyOf(b) === active);
    const j = i + offset;
    if (i < 0 || j < 0 || j >= blocks.length) return;
    const next = [...blocks];
    [next[i], next[j]] = [next[j], next[i]];
    saveBlocks(next);
  }
  const index = blocks.findIndex((b) => keyOf(b) === active);
  const visibleIndex = entries.findIndex((b) => keyOf(b) === active);
  const canEdit = editable && !busy;
  return (
    <section className="ocr-paper ocr-block-panel">
      <div className="ocr-strip">
        <h3>识别结果</h3>
        <span>{blocks.length} 个区域</span>
      </div>
      <div className="ocr-view-tools">
        <Select
          aria-label="筛选区域类型"
          size="small"
          value={filter}
          onChange={setFilter}
          options={[
            { value: 'all', label: '全部类型' },
            { value: 'unchecked', label: '待核对' },
            ...types.map((t) => ({ value: t, label: labels[t] || t })),
          ]}
        />
        <Button
          size="small"
          disabled={!entries.length || visibleIndex <= 0}
          onClick={() => select(keyOf(entries[visibleIndex - 1]))}
        >
          上一处
        </Button>
        <Button
          size="small"
          disabled={!entries.length || visibleIndex >= entries.length - 1}
          onClick={() => select(keyOf(entries[visibleIndex + 1]))}
        >
          下一处
        </Button>
        <Checkbox checked={showCrop} onChange={(e) => setShowCrop(e.target.checked)}>
          对照裁片
        </Checkbox>
      </div>
      <div className="ocr-block-list" ref={list}>
        {entries.map((b) => {
          const id = keyOf(b),
            idx = blocks.indexOf(b);
          return (
            <article key={id} data-block={id} className={active === id ? 'active' : ''}>
              <button className="ocr-block-pick" aria-pressed={active === id} onClick={() => select(id)}>
                <span>
                  {idx + 1} · {labels[b.label] || b.label}
                </span>
                {b.reviewed && (
                  <span>
                    <CheckOutlined /> 已核对
                  </span>
                )}
              </button>
              <div
                className="ocr-block-body"
                onClick={() => {
                  if (id !== active) select(id);
                }}
              >
                <BlockContent
                  block={b}
                  url={sourceMatches ? url : null}
                  data={data}
                  showCrop={showCrop}
                />
              </div>
              {active === id && (
                <div className="ocr-block-actions">
                  <Button size="small" type="link" onClick={onShowSource}>
                    定位原图
                  </Button>
                  {editable && (
                    <>
                      <Button
                        size="small"
                        disabled={!canEdit}
                        aria-label="编辑"
                        icon={<EditOutlined />}
                        onClick={() => setEdit(b)}
                      >
                        编辑
                      </Button>
                      <Button
                        size="small"
                        disabled={!canEdit}
                        onClick={() =>
                          saveBlocks(
                            blocks.map((item) =>
                              keyOf(item) === id ? { ...item, reviewed: !item.reviewed } : item,
                            ),
                          )
                        }
                      >
                        {b.reviewed ? '撤销核对' : '标为已核对'}
                      </Button>
                      <Button
                        size="small"
                        aria-label="上移阅读顺序"
                        disabled={!canEdit || index < 1}
                        icon={<ArrowUpOutlined />}
                        onClick={() => changePosition(-1)}
                      />
                      <Button
                        size="small"
                        aria-label="下移阅读顺序"
                        disabled={!canEdit || index >= blocks.length - 1}
                        icon={<ArrowDownOutlined />}
                        onClick={() => changePosition(1)}
                      />
                    </>
                  )}
                </div>
              )}
            </article>
          );
        })}
        {entries.length === 0 && <p className="ocr-muted">当前页没有符合条件的区域</p>}
      </div>
      {editable && (
        <div className="ocr-region-form">
          <div className="ocr-strip">
            <h4>局部识别</h4>
            {roi ? <Tag>自选区域</Tag> : selected ? <span>区域 {index + 1}</span> : null}
          </div>
          {roi && sourceMatches && <Crop url={url} data={data} box={roi} />}
          {availableModes.length ? (
            <Space wrap>
              <Select
                value={mode}
                aria-label="局部识别模式"
                disabled={regionBusy}
                onChange={setMode}
                options={availableModes.map(([value, label]) => ({ value, label }))}
              />
              <Button
                disabled={!canEdit || !sourceMatches || (!roi && !selected) || !caps[mode]}
                loading={regionBusy}
                onClick={() => onRegion(mode)}
              >
                识别选区
              </Button>
              {mode === 'spotting' && (
                <Button
                  disabled={!canEdit || !sourceMatches || !data.width || !data.height}
                  loading={regionBusy}
                  onClick={() => onRegion('spotting', true)}
                >
                  定位整页文字
                </Button>
              )}
            </Space>
          ) : (
            <p className="ocr-muted">识别服务就绪后可重新识别选区。</p>
          )}
          {candidate && wholePage && (
            <div className="ocr-candidate ocr-page-spots">
              <h4>整页文字定位</h4>
              <p>
                临时显示 {candidate.spotting?.rec_polys?.length ?? candidate.rec_polys?.length ?? 0}{' '}
                个定位框
              </p>
              <ol>
                {(candidate.spotting?.rec_texts || candidate.rec_texts || []).map((text, i) => (
                  <li key={i}>{text}</li>
                ))}
              </ol>
              <Space wrap>
                <Button size="small" onClick={onShowSource}>
                  查看定位框
                </Button>
                <Button size="small" onClick={dismiss}>
                  清除整页定位
                </Button>
              </Space>
            </div>
          )}
          {candidate && !wholePage && (
            <div className="ocr-candidate">
              <h4>候选结果</h4>
              <BlockContent block={candidate} url={url} data={data} />
              <Space>
                <Button size="small" type="primary" disabled={!canEdit} onClick={adopt}>
                  采用候选
                </Button>
                <Button size="small" onClick={dismiss}>
                  放弃候选
                </Button>
              </Space>
            </div>
          )}
        </div>
      )}
      <Editor
        block={edit}
        conflict={conflict}
        open={!!edit}
        close={() => setEdit(null)}
        busy={busy}
        save={(next) => saveBlocks(blocks.map((b) => (keyOf(b) === keyOf(next) ? next : b)))}
      />
    </section>
  );
}
