import { useState } from 'react';
import { Button, Checkbox, InputNumber } from 'antd';
import { keyOf } from './workbench';
import OcrMarkdown from '../OcrMarkdown';

export default function DocumentStructure({ structure, pages, editable, busy, save, navigate }) {
  const [open, setOpen] = useState(false);
  if (!structure) return null;
  const groups = structure.suggestions?.groups || [];
  const headings = structure.suggestions?.headings || [];
  const accepted = structure.accepted_groups || [];
  const levels = structure.accepted_headings || [];
  const acceptedIDs = accepted.map((g) => String(g.id ?? g));
  const refKey = (h) => `${h.page_number}:${h.block_id}`;
  function changeHead(h, level) {
    const next = levels.filter((q) => refKey(q) !== refKey(h));
    if (level) next.push({ page_number: h.page_number, block_id: h.block_id, level });
    save(acceptedIDs, next);
  }
  function findBlock(s) {
    return pages
      .find((p) => p.page_number === s.page_number)
      ?.data?.blocks?.find((b) => keyOf(b) === String(s.block_id));
  }
  if (!groups.length && !headings.length && !levels.length) return null;
  return (
    <div className="ocr-structure">
      <button className="ocr-disclose" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        文档结构 · {groups.length} 组续表 · {headings.length} 个标题 {open ? '▴' : '▾'}
      </button>
      {open && (
        <div>
          {groups.map((g) => {
            const id = String(g.id);
            return (
              <details key={id}>
                <summary>续表 · {g.sources.map((s) => `原文第 ${s.page_number} 页`).join('、')}</summary>
                {g.sources.map((s) => (
                  <div key={refKey(s)}>
                    <Button
                      type="link"
                      size="small"
                      onClick={() => navigate(s.page_number, String(s.block_id))}
                    >
                      查看第 {s.page_number} 页的源表
                    </Button>
                    <OcrMarkdown>{findBlock(s)?.content || '源表暂不可用'}</OcrMarkdown>
                  </div>
                ))}
                {g.content && (
                  <>
                    <strong>模型建议的合并效果</strong>
                    <OcrMarkdown>{g.content}</OcrMarkdown>
                  </>
                )}
                <p className="ocr-muted">导出按当前已修订的源表合并。</p>
                <Checkbox
                  checked={acceptedIDs.includes(id)}
                  disabled={!editable || busy}
                  onChange={(e) =>
                    save(
                      e.target.checked ? [...acceptedIDs, id] : acceptedIDs.filter((v) => v !== id),
                      levels,
                    )
                  }
                >
                  确认合并导出
                </Checkbox>
              </details>
            );
          })}
          {headings.length || levels.length ? (
            <div className="ocr-heading-list">
              <h4>标题层级</h4>
              {(headings.length ? headings : levels).map((h) => {
                const found = levels.find((q) => refKey(q) === refKey(h));
                return (
                  <div key={refKey(h)}>
                    <Checkbox
                      disabled={!editable || busy}
                      aria-label={`采用标题 ${h.title || ''}`}
                      checked={!!found}
                      onChange={(e) => changeHead(h, e.target.checked ? h.level || 1 : null)}
                    />
                    <Button
                      type="link"
                      size="small"
                      onClick={() => navigate(h.page_number, String(h.block_id))}
                    >
                      {h.title || findBlock(h)?.content || `第 ${h.page_number} 页标题`}
                    </Button>
                    <InputNumber
                      size="small"
                      aria-label="标题级别"
                      min={1}
                      max={6}
                      value={found?.level || h.level || 1}
                      disabled={!editable || busy || !found}
                      onChange={(v) => {
                        if (Number.isInteger(v) && v >= 1 && v <= 6) changeHead(h, v);
                      }}
                    />
                  </div>
                );
              })}
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
}
