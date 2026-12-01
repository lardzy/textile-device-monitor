import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Checkbox, Segmented, Space } from 'antd';
import {
  CompressOutlined,
  DragOutlined,
  MinusOutlined,
  PlusOutlined,
  SelectOutlined,
} from '@ant-design/icons';
import { isBox, keyOf, labels, pointsOf } from './workbench';

export function Crop({ url, data, box, label = '当前选区原图' }) {
  if (!url || !isBox(box)) return null;
  const [left, top, right, bottom] = box;
  return (
    <svg
      role="img"
      aria-label={label}
      className="ocr-crop"
      viewBox={`${left} ${top} ${right - left} ${bottom - top}`}
    >
      <image href={url} x="0" y="0" width={data.width} height={data.height} preserveAspectRatio="none" />
    </svg>
  );
}
function Rectangle({ box, ...rest }) {
  if (!isBox(box)) return null;
  return <rect x={box[0]} y={box[1]} width={box[2] - box[0]} height={box[3] - box[1]} {...rest} />;
}
export default function SourceView({
  data,
  blocks,
  active,
  select,
  roi,
  onDraw,
  url,
  imageError,
  view,
  setView,
  editable,
  candidate,
  onRetryImage,
  visible,
}) {
  const [zoom, setZoom] = useState(1);
  const [boxes, setBoxes] = useState(true);
  const [order, setOrder] = useState(false);
  const [tool, setTool] = useState('pan');
  const [draft, setDraft] = useState(null);
  const [native, setNative] = useState(null);
  const svg = useRef(null);
  const stage = useRef(null);
  const gesture = useRef(null);
  const sourceSpace = data?.coordinate_space || 'original';
  const same = sourceSpace === view;
  const width = (same ? data?.width : data?.source_width) || native?.width;
  const height = (same ? data?.height : data?.source_height) || native?.height;
  useEffect(() => {
    let current = true;
    setNative(null);
    setDraft(null);
    gesture.current = null;
    if (url) {
      const probe = new Image();
      probe.onload = () => {
        if (current) setNative({ width: probe.naturalWidth, height: probe.naturalHeight });
      };
      probe.src = url;
    }
    return () => {
      current = false;
    };
  }, [url]);
  useEffect(() => {
    if (!same || !active || !svg.current || !stage.current) return;
    const el = [...svg.current.querySelectorAll('[data-region]')].find(
      (n) => n.dataset.region === active,
    );
    if (!el) return;
    const region = el.getBoundingClientRect();
    const frame = stage.current.getBoundingClientRect();
    if (region.left < frame.left || region.right > frame.right)
      stage.current.scrollLeft += (region.left + region.right - frame.left - frame.right) / 2;
    if (region.top < frame.top || region.bottom > frame.bottom)
      stage.current.scrollTop += (region.top + region.bottom - frame.top - frame.bottom) / 2;
  }, [active, same, url, zoom, visible]);
  const point = (e) => {
    const r = svg.current.getBoundingClientRect();
    return [
      Math.round(Math.max(0, Math.min(width, ((e.clientX - r.left) * width) / r.width))),
      Math.round(Math.max(0, Math.min(height, ((e.clientY - r.top) * height) / r.height))),
    ];
  };
  const boxBetween = (a, b) => [
    Math.min(a[0], b[0]),
    Math.min(a[1], b[1]),
    Math.max(a[0], b[0]),
    Math.max(a[1], b[1]),
  ];
  function down(e) {
    if (e.button !== 0) return;
    const draw = tool === 'draw' && editable && same;
    if (!draw && e.target.closest('[data-region]')) return;
    if (!draw && e.pointerType === 'touch') return;
    e.currentTarget.setPointerCapture?.(e.pointerId);
    gesture.current = draw
      ? { draw: true, start: point(e) }
      : { x: e.clientX, y: e.clientY, left: stage.current.scrollLeft, top: stage.current.scrollTop };
    if (draw) setDraft(null);
  }
  function move(e) {
    const g = gesture.current;
    if (!g) return;
    if (g.draw) setDraft(boxBetween(g.start, point(e)));
    else {
      stage.current.scrollLeft = g.left + g.x - e.clientX;
      stage.current.scrollTop = g.top + g.y - e.clientY;
    }
  }
  function up(e) {
    if (gesture.current?.draw) {
      const box = boxBetween(gesture.current.start, point(e));
      if (box[2] - box[0] >= 2 && box[3] - box[1] >= 2) {
        onDraw(box);
        setTool('pan');
      }
    }
    gesture.current = null;
    setDraft(null);
  }
  const spot = candidate?.spotting || (candidate?.rec_polys ? candidate : null);
  return (
    <section className="ocr-paper ocr-source">
      <div className="ocr-strip">
        <h3>原件</h3>
        {sourceSpace === 'corrected' && (
          <Segmented
            size="small"
            value={view}
            options={[
              { label: '原图', value: 'original' },
              { label: '校正图', value: 'corrected' },
            ]}
            onChange={setView}
          />
        )}
      </div>
      <div className="ocr-view-tools">
        <Space.Compact>
          <Button
            size="small"
            aria-label="缩小"
            disabled={zoom <= 0.5}
            icon={<MinusOutlined />}
            onClick={() => setZoom((v) => Math.max(0.5, v - 0.25))}
          />
          <Button size="small" title="适合宽度" icon={<CompressOutlined />} onClick={() => setZoom(1)}>
            {Math.round(zoom * 100)}%
          </Button>
          <Button
            size="small"
            aria-label="放大"
            disabled={zoom >= 4}
            icon={<PlusOutlined />}
            onClick={() => setZoom((v) => Math.min(4, v + 0.25))}
          />
        </Space.Compact>
        <Checkbox checked={boxes} onChange={(e) => setBoxes(e.target.checked)}>
          区域框
        </Checkbox>
        <Checkbox checked={order} onChange={(e) => setOrder(e.target.checked)}>
          顺序
        </Checkbox>
        <Button
          size="small"
          title="平移"
          aria-label="平移原件"
          icon={<DragOutlined />}
          type={tool === 'pan' ? 'primary' : 'default'}
          onClick={() => setTool('pan')}
        />
        {editable && same && (
          <Button
            size="small"
            icon={<SelectOutlined />}
            type={tool === 'draw' ? 'primary' : 'default'}
            onClick={() => setTool((v) => (v === 'draw' ? 'pan' : 'draw'))}
          >
            画框
          </Button>
        )}
      </div>
      {!same && <div className="ocr-image-note">识别区域位于校正图，可切换至校正图核对。</div>}
      {tool === 'draw' && <div className="ocr-image-note">拖动选择要重新识别的区域</div>}
      <div className="ocr-image-stage" ref={stage}>
        {imageError ? (
          <Alert
            type="warning"
            message={imageError}
            action={
              <Button size="small" onClick={onRetryImage}>
                重试
              </Button>
            }
          />
        ) : !url || !width || !height ? (
          <p role="status">正在加载原页…</p>
        ) : (
          <svg
            ref={svg}
            className={`ocr-page-image ${tool === 'draw' ? 'drawing' : ''}`}
            viewBox={`0 0 ${width} ${height}`}
            style={{ width: `${zoom * 100}%`, aspectRatio: `${width}/${height}` }}
            aria-label={`${view === 'corrected' ? '校正图' : '原图'}与识别区域`}
            onPointerDown={down}
            onPointerMove={move}
            onPointerUp={up}
            onPointerCancel={() => {
              gesture.current = null;
              setDraft(null);
            }}
          >
            <image href={url} width={width} height={height} preserveAspectRatio="none" />
            {same &&
              blocks.map((b, i) => {
                const id = keyOf(b);
                const box = b.bbox_2d;
                if (!isBox(box) || (!boxes && !order && id !== active)) return null;
                const choose = () => {
                  if (tool !== 'draw') select(id);
                };
                return (
                  <g
                    key={id}
                    data-region={id}
                    className={`ocr-region ${active === id ? 'active' : ''}`}
                    role="button"
                    tabIndex={0}
                    aria-label={`区域 ${i + 1} ${labels[b.label] || b.label}`}
                    onClick={choose}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        choose();
                      }
                    }}
                  >
                    {pointsOf(b.polygon) ? (
                      <polygon points={b.polygon.map((p) => p.join(',')).join(' ')} />
                    ) : (
                      <Rectangle box={box} />
                    )}
                    {order && (
                      <text
                        x={box[0]}
                        y={Math.max(16, box[1] + 16)}
                        style={{ fontSize: Math.max(14, width / 64) }}
                      >
                        {i + 1}
                      </text>
                    )}
                    {(b.spotting?.rec_polys || b.rec_polys || []).filter(pointsOf).map((poly, index) => (
                      <polygon
                        className="ocr-spot"
                        key={index}
                        points={poly.map((p) => p.join(',')).join(' ')}
                      >
                        <title>{(b.spotting?.rec_texts || b.rec_texts || [])[index]}</title>
                      </polygon>
                    ))}
                  </g>
                );
              })}
            {same &&
              spot?.rec_polys?.filter(pointsOf).map((poly, i) => (
                <polygon key={i} className="ocr-spot" points={poly.map((p) => p.join(',')).join(' ')}>
                  <title>{spot.rec_texts?.[i]}</title>
                </polygon>
              ))}
            {same && <Rectangle box={draft || roi} className="ocr-drawn" />}
          </svg>
        )}
      </div>
    </section>
  );
}
