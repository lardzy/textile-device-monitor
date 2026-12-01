import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import SourceView from './SourceView';
import DocumentStructure from './DocumentStructure';

const blocks = [
  {
    id: 't1',
    label: 'table',
    content: '单元格',
    bbox_2d: [10, 20, 75, 110],
    polygon: [
      [10, 20],
      [75, 20],
      [75, 110],
      [10, 110],
    ],
  },
];
const input = {
  data: { width: 500, height: 800, source_width: 800, source_height: 500, coordinate_space: 'corrected' },
  blocks,
  url: 'blob:preview',
  active: 't1',
  select: vi.fn(),
  view: 'corrected',
  setView: vi.fn(),
  editable: true,
  onDraw: vi.fn(),
};
afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});
describe('source overlays', () => {
  it('renders model polygons only in their matching coordinate space', () => {
    const { container, rerender } = render(<SourceView {...input} />);
    expect(screen.getByRole('button', { name: '区域 1 表格' })).toHaveClass('active');
    expect(container.querySelector('g[data-region] polygon')).toHaveAttribute(
      'points',
      '10,20 75,20 75,110 10,110',
    );
    rerender(<SourceView {...input} view="original" />);
    expect(container.querySelector('g[data-region]')).toBeNull();
    expect(screen.queryByRole('button', { name: '画框' })).not.toBeInTheDocument();
    expect(screen.getByText('识别区域位于校正图，可切换至校正图核对。')).toBeVisible();
  });
  it('maps a reverse-direction drag back to full page pixels and preserves the four spotting corners', () => {
    vi.stubGlobal('PointerEvent', MouseEvent);
    const polys = [
      [
        [20, 35],
        [66, 23],
        [70, 39],
        [25, 55],
      ],
    ];
    const { container } = render(
      <SourceView {...input} candidate={{ spotting: { rec_texts: ['检测'], rec_polys: polys } }} />,
    );
    expect(container.querySelector('polygon.ocr-spot')).toHaveAttribute(
      'points',
      '20,35 66,23 70,39 25,55',
    );
    fireEvent.click(screen.getByRole('button', { name: /画\s*框/ }));
    const svg = container.querySelector('svg.ocr-page-image');
    Object.defineProperty(svg, 'getBoundingClientRect', {
      value: () => ({ left: 50, top: 20, width: 250, height: 400 }),
    });
    fireEvent.pointerDown(svg, { button: 0, clientX: 175, clientY: 120 });
    fireEvent.pointerMove(svg, { clientX: 75, clientY: 40 });
    fireEvent.pointerUp(svg, { clientX: 75, clientY: 40 });
    expect(input.onDraw).toHaveBeenCalledWith([50, 40, 250, 200]);
  });
});
it('presents cross-page sources separately and requires explicit approval for a merged export', () => {
  const sources = [
    { page_number: 2, block_id: 't1' },
    { page_number: 3, block_id: 't2' },
  ];
  const save = vi.fn();
  const navigate = vi.fn();
  const structure = {
    suggestions: {
      groups: [{ id: 'g', sources, content: '<table><tr><td>建议</td></tr></table>' }],
      headings: [],
    },
    accepted_groups: [],
    accepted_headings: [],
  };
  const pages = sources.map((s) => ({
    page_number: s.page_number,
    data: { blocks: [{ ...blocks[0], id: s.block_id, content: '表 ' + s.page_number }] },
  }));
  render(
    <DocumentStructure
      structure={structure}
      pages={pages}
      editable
      busy={false}
      save={save}
      navigate={navigate}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: /文档结构/ }));
  fireEvent.click(screen.getByText(/续表 · 原文第 2 页/));
  fireEvent.click(screen.getByRole('button', { name: /查看第 3 页/ }));
  expect(navigate).toHaveBeenCalledWith(3, 't2');
  expect(save).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('checkbox', { name: '确认合并导出' }));
  expect(save).toHaveBeenCalledWith(['g'], []);
});
