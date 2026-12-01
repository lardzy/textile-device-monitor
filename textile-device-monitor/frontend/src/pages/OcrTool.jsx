import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Drawer, Empty, Popconfirm, Space, message } from 'antd';
import { DeleteOutlined, HistoryOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import { ocrApi } from '../api/ocr';
import Prepare from './ocr/Prepare';
import Review from './ocr/Review';
import { friendlyError, readPref, savePref, statuses } from './ocr/workbench';
import './ocr/workbench.css';

const notices = {
  disabled: 'OCR 服务未启用',
  loading: 'OCR 模型正在加载，准备好后即可提交。',
  unavailable: '无法连接 OCR 服务，正在重新检测。',
  error: 'OCR 模型初始化失败，请检查服务日志。',
};
const states = {
  ready: '模型就绪',
  checking: '正在检测服务',
  disabled: '服务已关闭',
  loading: '模型加载中',
  unavailable: '服务离线',
  error: '模型异常',
};
const formatDate = (value) => {
  const d = new Date(value);
  return Number.isNaN(d.getTime())
    ? ''
    : d.toLocaleString('zh-CN', {
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
      });
};
export default function OcrTool({ navigationToggle }) {
  const [service, setService] = useState({ status: 'checking', capabilities: {} });
  const [stage, setStage] = useState('prepare');
  const [open, setOpen] = useState(false);
  const [batch, setBatch] = useState(null);
  const [history, setHistory] = useState([]);
  const [historyError, setHistoryError] = useState('');
  const [historyLoaded, setHistoryLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  const [startKey, setStartKey] = useState(0);
  const [refreshKey, setRefreshKey] = useState(0);
  const [resumeError, setResumeError] = useState('');
  const request = useRef(0);
  const batchReq = useRef(0);
  const [messages, holder] = message.useMessage();
  const report = (v) => messages.error(v);
  useEffect(() => {
    let active = true;
    let timer;
    async function probe() {
      let value;
      try {
        value = await ocrApi.getStatus();
      } catch {
        value = { status: 'unavailable', capabilities: {} };
      }
      if (!active) return;
      setService(value);
      timer = setTimeout(probe, value.status === 'ready' ? 30000 : 5000);
    }
    probe();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, []);
  const loadHistory = useCallback(async () => {
    const token = ++request.current;
    try {
      const data = await ocrApi.listBatches();
      if (token === request.current) {
        setHistory(data.items || []);
        setHistoryError('');
      }
    } catch (err) {
      if (token === request.current) setHistoryError(friendlyError(err));
    } finally {
      if (token === request.current) setHistoryLoaded(true);
    }
  }, []);
  async function showBatch(id) {
    const token = ++batchReq.current;
    try {
      const b = await ocrApi.getBatch(id);
      if (token !== batchReq.current) return;
      setBatch(b);
      setStage('review');
      savePref('last', id);
      setOpen(false);
      setResumeError('');
    } catch (err) {
      if (token !== batchReq.current) return;
      if (err.status === 404) {
        savePref('last', null);
        savePref(`batch:${id}`, null);
      }
      setResumeError(friendlyError(err));
    }
  }
  useEffect(() => {
    const id = readPref('last');
    if (id) showBatch(id);
    return () => {
      batchReq.current += 1;
      request.current += 1;
    };
  }, []);
  useEffect(() => {
    if (stage === 'prepare' || open) loadHistory();
  }, [open, stage, loadHistory]);
  const pendingHistory = history.some((b) =>
    b.jobs?.some((j) => ['queued', 'running'].includes(j.status)),
  );
  useEffect(() => {
    if (!pendingHistory || (stage !== 'prepare' && !open)) return undefined;
    const timer = setInterval(loadHistory, 5000);
    return () => clearInterval(timer);
  }, [pendingHistory, stage, open, loadHistory]);
  const batchId = batch?.batch_id;
  const pending = batch?.jobs?.some((j) => ['queued', 'running'].includes(j.status));
  useEffect(() => {
    let active = true;
    let timer;
    if (!batchId) return undefined;
    async function poll() {
      try {
        const b = await ocrApi.getBatch(batchId);
        if (!active) return;
        setBatch(b);
        if (!b.jobs.some((j) => ['running', 'queued'].includes(j.status))) return;
      } catch (err) {
        if (!active) return;
        if (err.status === 404) {
          setBatch(null);
          setStage('prepare');
          savePref('last', null);
          setResumeError('这份任务已删除或过期');
          return;
        }
      }
      timer = setTimeout(poll, 2400);
    }
    if (pending || refreshKey) poll();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [batchId, pending, refreshKey]);
  async function submit(files) {
    if (busy || !files.length) return;
    setBusy(true);
    try {
      const form = new FormData();
      files.forEach((f) => form.append('files', f.file));
      form.append(
        'file_options',
        JSON.stringify(files.map((f) => ({ page_range: f.range || null, options: f.options }))),
      );
      if (note.trim()) form.append('note', note.trim());
      const b = await ocrApi.createBatchJobs(form);
      batchReq.current += 1;
      setBatch(b);
      setStage('review');
      savePref('last', b.batch_id);
      setResumeError('');
      setStartKey((v) => v + 1);
      setNote('');
    } catch (err) {
      report(friendlyError(err));
    } finally {
      setBusy(false);
    }
  }
  async function remove(id) {
    try {
      await ocrApi.deleteBatch(id);
      savePref(`batch:${id}`, null);
      if (readPref('last') === id) savePref('last', null);
      if (batchId === id) {
        batchReq.current += 1;
        setBatch(null);
        setStage('prepare');
      }
      loadHistory();
    } catch (err) {
      report(friendlyError(err));
    }
  }
  function newBatch() {
    batchReq.current += 1;
    savePref('last', null);
    setStage('prepare');
    setResumeError('');
  }
  return (
    <main className="ocr-workbench">
      {holder}
      <header className="ocr-head">
        <div>
          {navigationToggle}
          <h1>文档识别</h1>
          <span className={`ocr-service-dot ${service.status}`}>
            {states[service.status] || service.status}
          </span>
        </div>
        <Space wrap>
          <Button aria-label="最近 7 天" icon={<HistoryOutlined />} onClick={() => setOpen(true)}>
            最近 7 天
          </Button>
          {stage === 'review' ? (
            <Button icon={<PlusOutlined />} onClick={newBatch}>
              新建识别
            </Button>
          ) : (
            batch && (
              <Button
                onClick={() => {
                  setStage('review');
                  savePref('last', batchId);
                }}
              >
                继续核对
              </Button>
            )
          )}
        </Space>
      </header>
      {notices[service.status] && (
        <Alert
          type={service.status === 'error' ? 'warning' : 'info'}
          showIcon
          message={notices[service.status]}
        />
      )}
      {resumeError && (
        <Alert type="warning" message={resumeError} closable onClose={() => setResumeError('')} />
      )}
      {stage === 'prepare' ? (
        <Prepare
          key={startKey}
          service={service.status}
          caps={service.capabilities || {}}
          onSubmit={submit}
          busy={busy}
          note={note}
          setNote={setNote}
        />
      ) : (
        batch && (
          <Review
            key={batchId}
            batch={batch}
            caps={service.capabilities || {}}
            ready={service.status === 'ready'}
            report={report}
            refresh={() => setRefreshKey((k) => k + 1)}
          />
        )
      )}
      {stage === 'prepare' && (
        <section className="ocr-paper ocr-recent">
          <div className="ocr-strip">
            <div>
              <h3>最近任务</h3>
              <small>此浏览器最近 7 天的识别记录</small>
            </div>
            <Button type="link" onClick={() => setOpen(true)}>
              查看全部
            </Button>
          </div>
          {historyError ? (
            <Alert
              type="warning"
              message={historyError}
              action={
                <Button size="small" onClick={loadHistory}>
                  重试
                </Button>
              }
            />
          ) : !historyLoaded ? (
            <p className="ocr-recent-empty" role="status">
              正在加载最近任务…
            </p>
          ) : history.length === 0 ? (
            <div className="ocr-recent-empty">
              <HistoryOutlined aria-hidden="true" />
              <p>暂无识别记录</p>
            </div>
          ) : (
            <div className="ocr-recent-list">
              {history.slice(0, 5).map((b) => {
                const list = b.jobs || [];
                const done = list.filter((j) => j.status === 'succeeded').length;
                const failed = list.filter((j) => ['failed', 'interrupted'].includes(j.status)).length;
                const active = list.find((j) => ['queued', 'running'].includes(j.status));
                const status = active ? statuses[active.status] : failed ? '含失败文件' : '已完成';
                return (
                  <div key={b.batch_id} className="ocr-recent-row">
                    <div className="ocr-recent-name">
                      <strong>
                        {list[0]?.original_filename || '识别批次'}
                        {list.length > 1 ? ` 等 ${list.length} 个文件` : ''}
                      </strong>
                      <span>{formatDate(b.created_at)}</span>
                    </div>
                    <div className="ocr-recent-progress">
                      <span>{status}</span>
                      <small>
                        {done} / {list.length} 个文件完成{failed ? ` · ${failed} 个失败` : ''}
                      </small>
                    </div>
                    <Button onClick={() => showBatch(b.batch_id)}>
                      {active ? '查看进度' : '继续核对'}
                    </Button>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      )}
      <Drawer
        title="最近 7 天的识别"
        width="min(460px, 100vw)"
        open={open}
        onClose={() => setOpen(false)}
        extra={<Button aria-label="刷新历史" icon={<ReloadOutlined />} onClick={loadHistory} />}
      >
        {historyError && (
          <Alert
            type="error"
            showIcon
            message={historyError}
            action={
              <Button size="small" onClick={loadHistory}>
                重试
              </Button>
            }
          />
        )}
        {!history.length && !historyError && <Empty description="此浏览器暂无识别记录" />}
        {history.map((b) => (
          <div key={b.batch_id} className="ocr-history-row">
            <button onClick={() => showBatch(b.batch_id)}>
              <strong>
                {b.jobs?.[0]?.original_filename || '识别批次'}
                {b.jobs?.length > 1 ? ` 等 ${b.jobs.length} 个文件` : ''}
              </strong>
              <small>
                {formatDate(b.created_at)} ·{' '}
                {(b.jobs || [])
                  .map((j) => statuses[j.status] || j.status)
                  .filter((v, i, a) => a.indexOf(v) === i)
                  .join(' / ')}
              </small>
            </button>
            <Popconfirm
              title="删除这批任务和识别结果？"
              okText="删除"
              cancelText="取消"
              onConfirm={() => remove(b.batch_id)}
            >
              <Button size="small" type="text" icon={<DeleteOutlined />} aria-label="删除批次" />
            </Popconfirm>
          </div>
        ))}
      </Drawer>
    </main>
  );
}
