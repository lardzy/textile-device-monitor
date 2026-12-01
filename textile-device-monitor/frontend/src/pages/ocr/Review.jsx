import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Dropdown, Select, Segmented, Space } from 'antd';
import { DownOutlined, ExportOutlined, FileWordOutlined, MenuFoldOutlined } from '@ant-design/icons';
import { saveAs } from 'file-saver';
import { ocrApi } from '../../api/ocr';
import OcrMarkdown from '../OcrMarkdown';
import SourceView from './SourceView';
import Blocks from './Blocks';
import DocumentStructure from './DocumentStructure';
import {
  formats,
  friendlyError,
  isHeading,
  keyOf,
  readPref,
  regionCandidate,
  savePref,
  statuses,
} from './workbench';

export default function Review({ batch, refresh, caps, ready, report }) {
  const pref = useRef(readPref(`batch:${batch.batch_id}`) || {}).current;
  const jobs = batch.jobs || [];
  const [target, setTarget] = useState(pref.jobId);
  const [number, setNumber] = useState(pref.number || 1);
  const [active, setActive] = useState(pref.block || '');
  const [roi, setROI] = useState(pref.roi || null);
  const [pane, setPane] = useState('result');
  const [filesOpen, setFilesOpen] = useState(false);
  const [origin, setOrigin] = useState(false);
  const [viewOverride, setViewOverride] = useState(null);
  const [result, setResult] = useState(null);
  const [version, setVersion] = useState(0);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  const [busy, setBusy] = useState(false);
  const [regionBusy, setRegionBusy] = useState(false);
  const [candidate, setCandidate] = useState(null);
  const [counter, setCounter] = useState(0);
  const [imageResource, setImageResource] = useState(null);
  const [imageError, setImageError] = useState('');
  const [retryImage, setRetryImage] = useState(0);
  const [exportScope, setExportScope] = useState('file');
  const [exportKind, setExportKind] = useState(null);
  const [status, setStatus] = useState(null);
  const job = jobs.find((j) => j.job_id === target) || jobs[0];
  const id = job?.job_id;
  const info = status?.job_id === id ? { ...job, ...status } : job;
  const pages = result?.json_data?.pages || [];
  const page = pages.find((p) => p.page_number === number);
  const data = page?.data || {};
  const blocks = data.blocks || [];
  const view = viewOverride || data.coordinate_space || 'original';
  const matches = view === (data.coordinate_space || 'original');
  const editable = info?.status === 'succeeded' && !!page && !origin && !conflict;
  const scope = `${id}:${number}:${origin}:${view}`;
  const scopeRef = useRef(scope);
  scopeRef.current = scope;
  const imageKey = `${id}:${number}:${view}`;
  const image = imageResource?.key === imageKey ? imageResource.url : null;
  const tx = useRef(false);
  const selection = useRef('');
  selection.current = `${scope}:${active}:${roi?.join(',') || ''}`;
  const [inspectJSON, setInspectJSON] = useState(false);
  const [editorGeneration, setEditorGeneration] = useState(0);
  const shownPages = info?.page_numbers?.length
    ? info.page_numbers
    : pages.length
      ? pages.map((p) => p.page_number)
      : [];

  useEffect(() => {
    let done = false;
    let timer;
    setStatus(null);
    if (!id) return undefined;
    async function poll() {
      try {
        const state = await ocrApi.getJob(id);
        if (done) return;
        setStatus(state);
        if (['queued', 'running'].includes(state.status)) timer = setTimeout(poll, 2200);
      } catch {
        if (!done) timer = setTimeout(poll, 4500);
      }
    }
    poll();
    return () => {
      done = true;
      clearTimeout(timer);
    };
  }, [id, counter, job?.status]);
  useEffect(() => {
    let done = false;
    setError('');
    if (
      !id ||
      !['succeeded', 'running', 'failed', 'interrupted'].includes(info?.status) ||
      (info.status !== 'succeeded' && !info.completed_pages)
    ) {
      setResult(null);
      return undefined;
    }
    ocrApi
      .getJobResult(id, origin)
      .then((r) => {
        if (done) return;
        setResult(r);
        setVersion(r.revision ?? 0);
      })
      .catch((err) => {
        if (!done) setError(friendlyError(err));
      });
    return () => {
      done = true;
    };
  }, [id, info?.status, info?.completed_pages, origin, counter]);
  useEffect(() => {
    if (!shownPages.length) return;
    if (!shownPages.includes(number)) {
      setNumber(shownPages[0]);
      setActive('');
      setROI(null);
    }
  }, [shownPages.join(','), number]);
  useEffect(() => {
    if (blocks.length && !blocks.some((b) => keyOf(b) === active) && !roi) setActive(keyOf(blocks[0]));
  }, [blocks, active, roi]);
  useEffect(() => {
    if (id) savePref(`batch:${batch.batch_id}`, { jobId: id, number, block: active, roi });
  }, [batch.batch_id, id, number, active, roi]);
  useEffect(() => {
    let current = true;
    let url;
    const controller = new AbortController();
    setImageResource(null);
    setImageError('');
    if (!id || !number || !shownPages.includes(number)) return undefined;
    ocrApi
      .pageImage(id, number, view, controller.signal)
      .then((blob) => {
        if (!current) return;
        url = URL.createObjectURL(blob);
        setImageResource({ key: imageKey, url });
      })
      .catch((err) => {
        if (current) setImageError(friendlyError(err));
      });
    return () => {
      current = false;
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [id, number, view, retryImage, shownPages.includes(number)]);
  function resetSelection() {
    setROI(null);
    setCandidate(null);
    setViewOverride(null);
    setConflict(false);
    setError('');
  }
  function chooseJob(j) {
    if (j.job_id === id) return;
    resetSelection();
    setResult(null);
    setOrigin(false);
    setStatus(null);
    setTarget(j.job_id);
    setActive('');
    setNumber(j.page_numbers?.[0] || 1);
  }
  function goPage(n, block = '') {
    resetSelection();
    setNumber(n);
    setActive(block);
    setFilesOpen(false);
  }
  function selectBlock(k) {
    setActive(k);
    setROI(null);
    setCandidate(null);
  }
  function refreshResult() {
    setCounter((c) => c + 1);
    setConflict(false);
    setCandidate(null);
    setEditorGeneration((x) => x + 1);
    refresh();
  }
  async function change(fn, apply) {
    if (tx.current) return false;
    tx.current = true;
    setBusy(true);
    const key = scope;
    try {
      const resp = await fn();
      if (key !== scopeRef.current) return false;
      apply(resp);
      setVersion(resp.revision);
      refresh();
      return true;
    } catch (err) {
      if (key !== scopeRef.current) return false;
      if (err.status === 409) setConflict(true);
      else report(friendlyError(err));
      return false;
    } finally {
      tx.current = false;
      setBusy(false);
    }
  }
  function saveBlocks(next, focusNew = false) {
    return change(
      () => ocrApi.savePage(id, number, { expected_revision: version, blocks: next }),
      (resp) => {
        setResult((r) => ({
          ...r,
          revision: resp.revision,
          json_data: {
            ...r.json_data,
            pages: r.json_data.pages.map((p) => (p.page_number === number ? resp.page : p)),
          },
        }));
        setCandidate(null);
        if (focusNew) {
          setROI(null);
          setActive(keyOf(resp.page.data.blocks.at(-1)));
        }
      },
    );
  }
  async function recognize(mode, wholePage = false) {
    const selected = blocks.find((b) => keyOf(b) === active);
    if (wholePage && (mode !== 'spotting' || !data.width || !data.height)) return;
    const box = wholePage ? [0, 0, data.width, data.height] : roi || selected?.bbox_2d;
    if (!box) return;
    const requestSelection = selection.current;
    const requestScope = scopeRef.current;
    const isCurrent = () =>
      wholePage ? scopeRef.current === requestScope : selection.current === requestSelection;
    setRegionBusy(true);
    setError('');
    setCandidate(null);
    try {
      const r = await ocrApi.recognizeRegion(id, number, {
        bbox_2d: box,
        mode,
        expected_revision: version,
        coordinate_space: data.coordinate_space || 'original',
      });
      if (isCurrent())
        setCandidate({
          block: regionCandidate(r.candidate, mode, roi ? null : selected?.label),
          revision: r.revision,
          replace: roi || wholePage ? null : active,
          wholePage,
        });
    } catch (err) {
      if (isCurrent()) {
        if (err.status === 409) setConflict(true);
        else setError(friendlyError(err));
      }
    } finally {
      setRegionBusy(false);
    }
  }
  async function adopt() {
    if (!candidate || candidate.wholePage) return;
    if (candidate.revision !== version) {
      setConflict(true);
      return;
    }
    const fresh = { ...candidate.block };
    delete fresh.block_id;
    delete fresh.id;
    let next;
    if (candidate.replace) {
      next = blocks.map((b) => (keyOf(b) === candidate.replace ? { ...b, ...fresh, reviewed: true } : b));
    } else next = [...blocks, { ...fresh, reviewed: true }];
    await saveBlocks(next, !candidate.replace);
  }
  function saveStructure(groups, headings) {
    return change(
      () =>
        ocrApi.saveStructure(id, {
          expected_revision: version,
          accepted_groups: groups,
          accepted_headings: headings,
        }),
      (resp) =>
        setResult((r) => ({
          ...r,
          revision: resp.revision,
          json_data: { ...r.json_data, document_structure: resp.document_structure },
        })),
    );
  }
  async function download(kind, copy = false) {
    const successes = (exportScope === 'file' ? [job] : jobs).filter((j) => j?.status === 'succeeded');
    if (!successes.length) return;
    setExportKind(kind);
    try {
      const states = await Promise.all(successes.map((j) => ocrApi.getJob(j.job_id)));
      const revisions = Object.fromEntries(
        states.map((j) => [j.job_id, j.job_id === id && !origin ? version : (j.revision ?? 0)]),
      );
      const blob = await ocrApi.export(kind, {
        job_ids: successes.map((j) => j.job_id),
        revisions,
        view: origin ? 'original' : 'current',
      });
      const name =
        exportScope === 'file'
          ? (job.original_filename || 'OCR').replace(/\.[^.]+$/, '')
          : `OCR批次-${batch.batch_id.slice(0, 8)}`;
      if (copy) {
        await navigator.clipboard.writeText(await blob.text());
      } else saveAs(blob, `${name}${origin ? '-机器原稿' : ''}.${kind}`);
    } catch (err) {
      if (err.status === 409) setConflict(true);
      else report(friendlyError(err));
    } finally {
      setExportKind(null);
    }
  }
  async function retry() {
    setBusy(true);
    try {
      await ocrApi.retry(id);
      setStatus(null);
      setCounter((c) => c + 1);
      refresh();
    } catch (err) {
      report(friendlyError(err));
    } finally {
      setBusy(false);
    }
  }
  const pending = jobs.some((j) => ['running', 'queued'].includes(j.status));
  const allowedExport =
    !conflict &&
    !regionBusy &&
    !busy &&
    (exportScope === 'file'
      ? info?.status === 'succeeded' && !!result
      : !pending && jobs.some((j) => j.status === 'succeeded'));
  const originalView = () => {
    setOrigin(!origin);
    setResult(null);
    resetSelection();
  };
  const titleList = pages.flatMap((p) =>
    (p.data?.blocks || []).filter(isHeading).map((b) => ({ ...b, page: p.page_number })),
  );
  const currentJobStatus = info?.status;
  const done = info?.completed_pages ?? (currentJobStatus === 'succeeded' ? pages.length : 0);
  const headingDepth = (block) =>
    result?.json_data?.document_structure?.accepted_headings?.find(
      (h) => h.page_number === block.page && String(h.block_id) === keyOf(block),
    )?.level || 1;
  return (
    <section className="ocr-review">
      <div className="ocr-review-bar">
        <div>
          <strong>{job?.original_filename || '批次文件'}</strong>
          <span className={`ocr-status ${currentJobStatus || ''}`}>
            {statuses[currentJobStatus] || '加载中'}
          </span>
          {info?.page_count > 0 && (
            <small>
              {done} / {info.page_count} 页
              {info.current_page ? ` · 正在识别原文第 ${info.current_page} 页` : ''}
            </small>
          )}
        </div>
        <div className="ocr-export">
          {origin && (
            <span className="ocr-export-version">
              {exportScope === 'batch' ? '导出整批机器原稿' : '导出机器原稿'}
            </span>
          )}
          <Select
            size="small"
            aria-label="导出范围"
            value={exportScope}
            onChange={setExportScope}
            options={[
              { value: 'file', label: '当前文件' },
              { value: 'batch', label: '整批成功文件' },
            ]}
          />
          <Button
            type="primary"
            disabled={!allowedExport || !!exportKind}
            loading={exportKind === 'docx'}
            aria-label="导出 Word"
            icon={<FileWordOutlined />}
            onClick={() => download('docx')}
          >
            导出 Word
          </Button>
          <Dropdown
            trigger={['click']}
            disabled={!allowedExport || !!exportKind}
            menu={{
              items: [
                ...['xlsx', 'md', 'json'].map((kind) => ({ key: kind, label: `导出 ${formats[kind]}` })),
                { key: 'copy', label: '复制 Markdown' },
              ],
              onClick: ({ key }) => (key === 'copy' ? download('md', true) : download(key)),
            }}
          >
            <Button aria-label="更多导出格式" icon={<ExportOutlined />}>
              <DownOutlined />
            </Button>
          </Dropdown>
        </div>
      </div>
      {error && (
        <Alert
          type="error"
          message={error}
          action={
            <Button size="small" onClick={refreshResult}>
              重新加载
            </Button>
          }
        />
      )}
      {conflict && (
        <Alert
          type="warning"
          message="结果已被其他窗口修改。请载入最新修订后重新核对。"
          action={
            <Button size="small" onClick={refreshResult}>
              载入最新修订
            </Button>
          }
        />
      )}
      {['failed', 'interrupted'].includes(currentJobStatus) && (
        <Alert
          type="error"
          message={friendlyError(info.error_message || info.error_code || '识别已中断')}
          action={
            <Button size="small" disabled={!ready || busy} onClick={retry}>
              重试此文件
            </Button>
          }
        />
      )}
      <div className="ocr-small-tools">
        <Button size="small" icon={<MenuFoldOutlined />} onClick={() => setFilesOpen((v) => !v)}>
          文件与原页
        </Button>
        <Segmented
          size="small"
          value={pane}
          onChange={setPane}
          options={[
            { value: 'source', label: '原件' },
            { value: 'result', label: '结果' },
          ]}
        />
      </div>
      <div className={`ocr-review-grid pane-${pane} ${filesOpen ? 'files-open' : ''}`}>
        <nav className="ocr-paper ocr-nav" aria-label="批次文件与原页">
          <h3>文件与原页</h3>
          {jobs.map((j, i) => (
            <div key={j.job_id}>
              <button
                className={`ocr-nav-file ${j.job_id === id ? 'selected' : ''}`}
                onClick={() => chooseJob(j)}
              >
                <strong>
                  {i + 1}. {j.original_filename}
                </strong>
                <small>{statuses[j.status] || j.status}</small>
              </button>
              {j.job_id === id && (
                <div className="ocr-page-nav">
                  {shownPages.map((n) => (
                    <button
                      key={n}
                      aria-current={n === number ? 'page' : undefined}
                      onClick={() => goPage(n)}
                    >
                      第 {n} 页
                    </button>
                  ))}
                </div>
              )}
            </div>
          ))}
          {titleList.length > 0 && (
            <details>
              <summary>标题目录</summary>
              {titleList.map((h) => (
                <button
                  key={`${h.page}:${keyOf(h)}`}
                  className="ocr-title-link"
                  style={{ paddingInlineStart: Math.min(5, headingDepth(h) - 1) * 10 + 4 }}
                  onClick={() => goPage(h.page, keyOf(h))}
                >
                  {h.content}
                </button>
              ))}
            </details>
          )}
        </nav>
        <div className="ocr-source-col">
          <SourceView
            visible={pane === 'source'}
            data={data}
            blocks={blocks}
            active={active}
            select={(v) => {
              selectBlock(v);
              setPane('result');
            }}
            roi={roi}
            onDraw={(box) => {
              setROI(box);
              setActive('');
              setCandidate(null);
              setPane('result');
            }}
            editable={editable && ready && !regionBusy}
            url={image}
            imageError={imageError}
            onRetryImage={() => setRetryImage((v) => v + 1)}
            view={view}
            setView={(v) => {
              setViewOverride(v);
              setCandidate(null);
            }}
            candidate={candidate?.block}
          />
        </div>
        <div className="ocr-result-col">
          <div className="ocr-result-toolbar">
            <span>{origin ? '机器原稿' : `当前修订 v${version}`}</span>
            {info?.status === 'succeeded' && (
              <Button size="small" disabled={busy || regionBusy} onClick={originalView}>
                {origin ? '返回当前修订' : '查看机器原稿'}
              </Button>
            )}
          </div>
          {page ? (
            <Blocks
              key={`${id}:${number}:${origin}:${editorGeneration}`}
              data={data}
              blocks={blocks}
              url={image}
              active={active}
              select={selectBlock}
              editable={editable}
              visible={pane === 'result'}
              sourceMatches={matches}
              caps={ready ? caps : {}}
              busy={busy || regionBusy}
              conflict={conflict}
              regionBusy={regionBusy}
              onShowSource={() => {
                setViewOverride(data.coordinate_space || 'original');
                setPane('source');
              }}
              saveBlocks={saveBlocks}
              roi={roi}
              onRegion={recognize}
              candidate={candidate?.block}
              wholePage={candidate?.wholePage}
              adopt={adopt}
              dismiss={() => setCandidate(null)}
            />
          ) : (
            <div className="ocr-paper ocr-empty">
              {result?.markdown_text && !pages.length ? (
                <OcrMarkdown>{result.markdown_text}</OcrMarkdown>
              ) : (
                <p>
                  {['queued', 'running'].includes(currentJobStatus)
                    ? '本页完成后即可核对'
                    : '暂无可核对的页内容'}
                </p>
              )}
            </div>
          )}
          {result && (
            <details
              className="ocr-json-inspect"
              open={inspectJSON}
              onToggle={(e) => setInspectJSON(e.currentTarget.open)}
            >
              <summary>结构化 JSON</summary>
              {inspectJSON && <pre>{JSON.stringify(result.json_data, null, 2)}</pre>}
            </details>
          )}
          <DocumentStructure
            structure={result?.json_data?.document_structure}
            pages={pages}
            editable={editable}
            busy={busy}
            save={saveStructure}
            navigate={goPage}
          />
        </div>
      </div>
    </section>
  );
}
