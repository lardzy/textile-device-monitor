import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Input, InputNumber, Space } from 'antd';
import {
  ArrowDownOutlined,
  ArrowUpOutlined,
  DeleteOutlined,
  FileImageOutlined,
  FilePdfOutlined,
  FileAddOutlined,
  LeftOutlined,
  RightOutlined,
} from '@ant-design/icons';
import { formatRange, parseRange } from './workbench';

const OPTIONS = {
  orientation: '自动纠正方向',
  unwarp: '照片展平',
  image_ocr: '识别插图内文字',
  merge_tables: '发现跨页续表',
  relevel_titles: '分析标题层级',
};
const IMAGE_TYPES = /\.(png|jpe?g|webp)$/i;
let pdfLibrary;
async function openPdf(file) {
  pdfLibrary ??= Promise.all([
    import('pdfjs-dist/legacy/build/pdf.mjs'),
    import('pdfjs-dist/legacy/build/pdf.worker.min.mjs?worker&url'),
  ]).then(([library, worker]) => {
    library.GlobalWorkerOptions.workerSrc = worker.default;
    return library;
  });
  const library = await pdfLibrary;
  return library.getDocument({
    data: await file.arrayBuffer(),
    isEvalSupported: false,
    useSystemFonts: true,
  }).promise;
}
function LocalPage({ item }) {
  const canvas = useRef(null);
  const [error, setError] = useState('');
  useEffect(() => {
    setError('');
    if (!item?.pdf) return undefined;
    let active = true;
    let renderTask;
    async function render() {
      try {
        const page = await item.pdf.getPage(item.number);
        if (!active) return;
        const size = page.getViewport({ scale: 1 });
        const viewport = page.getViewport({
          scale: Math.min(2, 1300 / Math.max(size.width, size.height)),
        });
        const node = canvas.current;
        node.width = Math.ceil(viewport.width);
        node.height = Math.ceil(viewport.height);
        renderTask = page.render({ canvasContext: node.getContext('2d'), viewport });
        await renderTask.promise;
      } catch (err) {
        if (active) setError(err.message);
      }
    }
    render();
    return () => {
      active = false;
      renderTask?.cancel();
    };
  }, [item?.id, item?.pdf, item?.number]);
  if (error || item.error) return <Alert type="error" message={error || item.error} />;
  if (item.pdf) return <canvas ref={canvas} aria-label={`${item.file.name} 原文第 ${item.number} 页`} />;
  if (item.url)
    return (
      <img
        src={item.url}
        onError={() => setError('图片预览失败，请检查文件格式。')}
        alt={`${item.file.name} 原件`}
      />
    );
  return <p role="status">正在读取原件…</p>;
}
export default function Prepare({ service, caps, onSubmit, busy, note, setNote }) {
  const [files, setFiles] = useState([]);
  const [selected, setSelected] = useState('');
  const [error, setError] = useState('');
  const [dragging, setDragging] = useState(false);
  const input = useRef(null);
  const resources = useRef(new Map());
  const seq = useRef(0);
  function release(id) {
    const resource = resources.current.get(id);
    resource?.pdf?.destroy();
    if (resource?.url) URL.revokeObjectURL(resource.url);
    resources.current.delete(id);
  }
  useEffect(() => () => [...resources.current.keys()].forEach(release), []);
  function update(id, value) {
    setFiles((before) => before.map((f) => (f.id === id ? { ...f, ...value } : f)));
  }
  async function addFiles(incoming) {
    setError('');
    let remaining = 10 - resources.current.size;
    const added = [];
    for (const file of incoming) {
      if (!remaining) {
        setError('每批最多 10 个文件');
        break;
      }
      const isPdf = /\.pdf$/i.test(file.name);
      if ((!isPdf && !IMAGE_TYPES.test(file.name)) || !file.size || file.size > 30 * 1024 * 1024) {
        setError(`${file.name} 无法加入。请选择不超过 30 MB 的 PDF、PNG、JPEG 或 WebP 文件。`);
        continue;
      }
      const id = String(++seq.current);
      const url = isPdf ? null : URL.createObjectURL(file);
      const item = {
        id,
        file,
        url,
        isPdf,
        pdf: null,
        count: isPdf ? 0 : 1,
        number: 1,
        range: '',
        options: {},
      };
      resources.current.set(id, { url });
      added.push(item);
      remaining -= 1;
      if (isPdf) {
        openPdf(file)
          .then((pdf) => {
            const current = resources.current.get(id);
            if (!current) {
              pdf.destroy();
              return;
            }
            current.pdf = pdf;
            update(id, { pdf, count: pdf.numPages, range: pdf.numPages > 30 ? '1-30' : '' });
          })
          .catch(() => update(id, { error: '无法打开 PDF 预览。请检查文件是否损坏或受密码保护。' }));
      }
    }
    if (added.length) {
      setFiles((before) => [...before, ...added]);
      setSelected((before) => before || added[0].id);
    }
  }
  const active = files.find((f) => f.id === selected) || files[0];
  const pagesFor = (item) =>
    item.count && item.range !== null ? parseRange(item.range, item.count) : [];
  const safePages = (item) => {
    try {
      return pagesFor(item);
    } catch {
      return [];
    }
  };
  const pages = active ? safePages(active) : [];
  const count = files.reduce((n, f) => n + safePages(f).length, 0);
  function move(index, delta) {
    setFiles((before) => {
      const next = [...before];
      [next[index], next[index + delta]] = [next[index + delta], next[index]];
      return next;
    });
  }
  function submit() {
    try {
      for (const f of files) {
        const numbers = pagesFor(f);
        if (!numbers.length || numbers.length > 30) throw new Error(`${f.file.name} 请选择 1 至 30 页`);
      }
      onSubmit(files);
    } catch (err) {
      setError(err.message);
    }
  }
  return (
    <section className="ocr-prepare">
      <div
        className={`ocr-drop ${active ? '' : 'ocr-drop-empty'} ${dragging ? 'is-over' : ''}`}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          if (!busy) addFiles(e.dataTransfer.files);
        }}
      >
        <FileAddOutlined aria-hidden="true" />
        <div>
          <strong>{active ? '继续添加文件' : '拖入检验单、扫描件或照片'}</strong>
          <p>PDF、PNG、JPEG、WebP · 每批 10 个文件 · 单文件 30 MB</p>
        </div>
        <Button
          type={active ? 'default' : 'primary'}
          size={active ? 'middle' : 'large'}
          disabled={busy}
          onClick={() => input.current.click()}
        >
          选择文件
        </Button>
        <input
          ref={input}
          aria-label="上传文件"
          type="file"
          multiple
          hidden
          accept=".pdf,.png,.jpg,.jpeg,.webp"
          onChange={(e) => {
            addFiles(e.target.files);
            e.target.value = '';
          }}
        />
      </div>
      {error && <Alert type="error" message={error} closable onClose={() => setError('')} />}
      {active && (
        <div className="ocr-prepare-grid">
          <div className="ocr-paper ocr-file-list">
            <h3>文件顺序</h3>
            {files.map((f, i) => (
              <div key={f.id} className={`ocr-file-row ${f.id === active.id ? 'selected' : ''}`}>
                <button
                  className="ocr-file-choice"
                  onClick={() => setSelected(f.id)}
                  aria-pressed={f.id === active.id}
                >
                  {f.isPdf ? <FilePdfOutlined /> : <FileImageOutlined />}
                  <span>
                    <strong>{f.file.name}</strong>
                    <small>{f.count ? `已选 ${safePages(f).length} / ${f.count} 页` : '读取中'}</small>
                  </span>
                </button>
                <div className="ocr-controls">
                  <Button
                    size="small"
                    type="text"
                    aria-label={`上移 ${f.file.name}`}
                    icon={<ArrowUpOutlined />}
                    disabled={busy || i === 0}
                    onClick={() => move(i, -1)}
                  />
                  <Button
                    size="small"
                    type="text"
                    aria-label={`下移 ${f.file.name}`}
                    icon={<ArrowDownOutlined />}
                    disabled={busy || i === files.length - 1}
                    onClick={() => move(i, 1)}
                  />
                  <Button
                    size="small"
                    type="text"
                    aria-label={`移除 ${f.file.name}`}
                    icon={<DeleteOutlined />}
                    disabled={busy}
                    onClick={() => {
                      release(f.id);
                      setFiles((current) => current.filter((v) => v.id !== f.id));
                    }}
                  />
                </div>
              </div>
            ))}
          </div>
          <div className="ocr-paper">
            <div className="ocr-strip">
              <h3>{active.file.name}</h3>
              <span>原件预览</span>
            </div>
            <div className="ocr-local-preview">
              <LocalPage item={active} />
            </div>
            {active.count > 0 && (
              <div className="ocr-strip ocr-page-picker">
                <Space>
                  <Button
                    aria-label="上一页"
                    icon={<LeftOutlined />}
                    disabled={active.number <= 1}
                    onClick={() => update(active.id, { number: active.number - 1 })}
                  />
                  <span>原文</span>
                  <InputNumber
                    aria-label="预览原页码"
                    min={1}
                    max={active.count}
                    value={active.number}
                    onChange={(number) => {
                      if (Number.isInteger(number) && number >= 1 && number <= active.count)
                        update(active.id, { number });
                    }}
                  />
                  <span>/ {active.count} 页</span>
                  <Button
                    aria-label="下一页"
                    icon={<RightOutlined />}
                    disabled={active.number >= active.count}
                    onClick={() => update(active.id, { number: active.number + 1 })}
                  />
                </Space>
                <Checkbox
                  disabled={busy}
                  checked={pages.includes(active.number)}
                  onChange={(e) => {
                    const chosen = e.target.checked
                      ? [...pages, active.number]
                      : pages.filter((p) => p !== active.number);
                    update(active.id, { range: chosen.length ? formatRange(chosen) : null });
                  }}
                >
                  识别本页
                </Checkbox>
              </div>
            )}
            <div className="ocr-options">
              <label>
                本文件识别页码
                <Input
                  aria-label="本文件识别页码"
                  disabled={busy || !active.count}
                  placeholder="例如：1-3,5,8-10"
                  value={active.range ?? ''}
                  onChange={(e) => update(active.id, { range: e.target.value })}
                />
              </label>
              <span>
                {active.range === null
                  ? '尚未选择页'
                  : active.range === ''
                    ? '全部页'
                    : `已选 ${pages.length} 页`}
              </span>
              {active.count > 1 && (
                <Button
                  size="small"
                  disabled={busy}
                  onClick={() => update(active.id, { range: String(active.number) })}
                >
                  仅当前页
                </Button>
              )}
              <details>
                <summary>识别选项</summary>
                <div className="ocr-checks">
                  {Object.entries(OPTIONS)
                    .filter(([key]) => caps[key])
                    .map(([key, label]) => (
                      <Checkbox
                        key={key}
                        disabled={busy}
                        checked={!!active.options[key]}
                        onChange={(e) =>
                          update(active.id, { options: { ...active.options, [key]: e.target.checked } })
                        }
                      >
                        {label}
                      </Checkbox>
                    ))}
                  <Input
                    aria-label="批次备注"
                    placeholder="批次备注（可选）"
                    value={note}
                    disabled={busy}
                    onChange={(e) => setNote(e.target.value)}
                  />
                </div>
              </details>
            </div>
          </div>
        </div>
      )}
      {active && (
        <div className="ocr-submit">
          <span>
            {files.length} 个文件 · 已选 {count} 页
          </span>
          <Button
            type="primary"
            size="large"
            loading={busy}
            disabled={service !== 'ready' || !files.length || files.some((f) => !f.count)}
            onClick={submit}
          >
            提交识别
          </Button>
        </div>
      )}
    </section>
  );
}
