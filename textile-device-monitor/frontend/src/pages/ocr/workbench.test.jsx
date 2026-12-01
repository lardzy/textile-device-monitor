import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ocrApi } from '../../api/ocr';
import Prepare from './Prepare';
import Review from './Review';
import { BlockContent, readCells, writeCells } from './Blocks';
import { formatRange, parseRange, regionCandidate } from './workbench';

vi.mock('../../api/ocr', () => ({
  ocrApi: {
    getJob: vi.fn(),
    getJobResult: vi.fn(),
    pageImage: vi.fn(),
    savePage: vi.fn(),
    recognizeRegion: vi.fn(),
    export: vi.fn(),
    saveStructure: vi.fn(),
  },
}));
vi.mock('file-saver', () => ({ saveAs: vi.fn() }));
const job = {
  job_id: 'job-A',
  original_filename: '扫描.pdf',
  upload_index: 1,
  status: 'succeeded',
  revision: 4,
  page_numbers: [3],
  completed_pages: 1,
  page_count: 1,
};
const original = [
  { id: 'txt', label: 'text', content: '原文试样 Q-012', bbox_2d: [2, 3, 40, 43] },
  {
    id: 'tab',
    label: 'table',
    content: '<table><tr><th colspan="2">检验表</th></tr><tr><td>甲</td><td>10.2</td></tr></table>',
    bbox_2d: [5, 50, 90, 95],
  },
];
const page = (blocks) => ({
  page_number: 3,
  data: { width: 100, height: 100, coordinate_space: 'original', blocks },
});
const response = (blocks = original, revision = 4) => ({
  revision,
  json_data: { pages: [page(blocks)] },
});
function mount(ready = true) {
  return render(
    <Review
      batch={{ batch_id: 'BATCH', jobs: [job] }}
      refresh={vi.fn()}
      caps={{ ocr: true, table: true, spotting: true }}
      ready={ready}
      report={vi.fn()}
    />,
  );
}
beforeEach(() => {
  vi.clearAllMocks();
  URL.createObjectURL = vi.fn(() => 'blob:local-test');
  URL.revokeObjectURL = vi.fn();
  ocrApi.getJob.mockResolvedValue(job);
  ocrApi.getJobResult.mockResolvedValue(response());
  ocrApi.pageImage.mockResolvedValue(new Blob());
  ocrApi.export.mockResolvedValue(new Blob());
});

describe('per-file pages and order', () => {
  it('keeps original page numbering and validates bounds', () => {
    expect(parseRange('3,1-2,3', 4)).toEqual([1, 2, 3]);
    expect(formatRange([5, 4, 3, 1])).toBe('1,3-5');
    expect(() => parseRange('0,2', 3)).toThrow();
    expect(() => parseRange('3-4', 3)).toThrow();
    expect(() => parseRange('2-1', 3)).toThrow();
  });
  it('submits after reordering and removing local files', async () => {
    const submit = vi.fn();
    render(
      <Prepare service="ready" caps={{}} onSubmit={submit} busy={false} note="" setNote={vi.fn()} />,
    );
    const files = ['甲.png', '乙.jpg', '丙.png'].map(
      (name) => new File(['image'], name, { type: 'image/png' }),
    );
    fireEvent.change(screen.getByLabelText('上传文件'), { target: { files } });
    fireEvent.click(await screen.findByLabelText('上移 丙.png'));
    fireEvent.click(screen.getByLabelText('移除 甲.png'));
    fireEvent.click(screen.getByRole('button', { name: '提交识别' }));
    expect(submit.mock.calls[0][0].map((f) => f.file.name)).toEqual(['丙.png', '乙.jpg']);
  });
});
describe('review by original page and region', () => {
  it('preserves merged cells and treats edited cell text as literal text', () => {
    const cells = readCells(original[1].content);
    cells[1][1].text = '<img src=x>\n10.5';
    const output = writeCells(cells);
    expect(output).toContain('colspan="2"');
    expect(output).toContain('&lt;img src=x&gt;');
    expect(readCells(output)).toEqual(cells);
  });
  it('opens original page 3, saves a cell while offline and exports that revision', async () => {
    ocrApi.savePage.mockImplementation(async (id, n, req) => ({ revision: 5, page: page(req.blocks) }));
    mount(false);
    fireEvent.click(await screen.findByRole('button', { name: '2 · 表格' }));
    fireEvent.click(screen.getByRole('button', { name: /编\s*辑/ }));
    const dlg = await screen.findByRole('dialog');
    fireEvent.change(within(dlg).getByLabelText('第2行 第2格'), { target: { value: '10.5' } });
    fireEvent.click(within(dlg).getByRole('button', { name: '保存修订' }));
    await waitFor(() => expect(ocrApi.savePage).toHaveBeenCalledTimes(1));
    const [id, n, payload] = ocrApi.savePage.mock.calls[0];
    expect([id, n, payload.expected_revision]).toEqual(['job-A', 3, 4]);
    expect(readCells(payload.blocks[1].content)[0][0].colSpan).toBe(2);
    expect(readCells(payload.blocks[1].content)[1][1].text).toBe('10.5');
    fireEvent.click(await screen.findByRole('button', { name: /导出 Word/ }));
    await waitFor(() =>
      expect(ocrApi.export).toHaveBeenCalledWith('docx', {
        job_ids: ['job-A'],
        revisions: { 'job-A': 5 },
        view: 'current',
      }),
    );
    expect(ocrApi.pageImage).toHaveBeenCalledWith('job-A', 3, 'original', expect.anything());
  });
  it('only applies a local recognition candidate after explicit adoption', async () => {
    const candidate = { label: 'ocr', content: '候选 Q-021', bbox_2d: original[0].bbox_2d };
    ocrApi.recognizeRegion.mockResolvedValue({ revision: 4, candidate });
    ocrApi.savePage.mockImplementation(async (id, n, req) => ({ revision: 5, page: page(req.blocks) }));
    mount();
    fireEvent.click(await screen.findByRole('button', { name: '1 · 正文' }));
    fireEvent.click(screen.getByRole('button', { name: '识别选区' }));
    await screen.findByText('候选 Q-021');
    expect(ocrApi.savePage).not.toHaveBeenCalled();
    expect(ocrApi.recognizeRegion).toHaveBeenCalledWith('job-A', 3, {
      bbox_2d: original[0].bbox_2d,
      coordinate_space: 'original',
      mode: 'ocr',
      expected_revision: 4,
    });
    fireEvent.click(screen.getByRole('button', { name: '采用候选' }));
    await waitFor(() => expect(ocrApi.savePage).toHaveBeenCalledTimes(1));
    expect(ocrApi.savePage.mock.calls[0][2].blocks[0]).toMatchObject({
      id: 'txt',
      content: '候选 Q-021',
    });
  });
  it('preserves the local version on a concurrent write conflict', async () => {
    ocrApi.savePage.mockRejectedValue(Object.assign(new Error('revision_conflict'), { status: 409 }));
    mount();
    fireEvent.click(await screen.findByRole('button', { name: '标为已核对' }));
    expect(await screen.findByRole('button', { name: '载入最新修订' })).toBeVisible();
    expect(screen.getByText('当前修订 v4')).toBeVisible();
  });
});

it('preserves a heading when rereading it as text and names new region text semantically', () => {
  const value = { label: 'ocr', content: '检验方法' };
  expect(regionCandidate(value, 'ocr', 'doc_title').label).toBe('doc_title');
  expect(regionCandidate(value, 'ocr', null).label).toBe('text');
  expect(regionCandidate(value, 'table', 'doc_title')).toBe(value);
});

it('exports machine original when that version is on screen', async () => {
  mount();
  await screen.findByRole('button', { name: '1 · 正文' });
  fireEvent.click(screen.getByRole('button', { name: '查看机器原稿' }));
  await waitFor(() => expect(ocrApi.getJobResult).toHaveBeenCalledWith('job-A', true));
  expect(await screen.findByText('导出机器原稿')).toBeVisible();
  const button = screen.getByRole('button', { name: '导出 Word' });
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
  await waitFor(() =>
    expect(ocrApi.export).toHaveBeenCalledWith('docx', {
      job_ids: ['job-A'],
      revisions: { 'job-A': 4 },
      view: 'original',
    }),
  );
});

it('uses full image dimensions for whole-page spotting while a smaller block is selected, without saving', async () => {
  const polygon = [
    [1, 2],
    [45, 3],
    [44, 10],
    [2, 9],
  ];
  ocrApi.recognizeRegion.mockResolvedValue({
    revision: 4,
    candidate: {
      label: 'spotting',
      content: '核对内容',
      bbox_2d: [0, 0, 100, 100],
      spotting: { rec_texts: ['核对内容'], rec_polys: [polygon] },
    },
  });
  const { container } = mount();
  fireEvent.click(await screen.findByRole('button', { name: '1 · 正文' }));
  fireEvent.mouseDown(screen.getByRole('combobox', { name: '局部识别模式' }));
  fireEvent.click(screen.getByText('精确文字定位', { selector: '.ant-select-item-option-content' }));
  fireEvent.click(screen.getByRole('button', { name: '定位整页文字' }));
  expect(await screen.findByText('临时显示 1 个定位框')).toBeVisible();
  expect(ocrApi.recognizeRegion).toHaveBeenCalledWith('job-A', 3, {
    mode: 'spotting',
    bbox_2d: [0, 0, 100, 100],
    coordinate_space: 'original',
    expected_revision: 4,
  });
  expect(container.querySelector('svg.ocr-page-image > polygon.ocr-spot')).toHaveAttribute(
    'points',
    '1,2 45,3 44,10 2,9',
  );
  expect(screen.queryByRole('button', { name: '采用候选' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '清除整页定位' }));
  expect(container.querySelector('svg.ocr-page-image > polygon.ocr-spot')).toBeNull();
  expect(ocrApi.savePage).not.toHaveBeenCalled();
});
it('displays the original chart crop with model pipe data as a table and retains non-tabular text', () => {
  const block = {
    label: 'chart',
    bbox_2d: [2, 8, 80, 65],
    content: '类别 | 试样长度 (mm)\nA | 2\nB | 3\nC | 4',
  };
  const { rerender } = render(
    <BlockContent block={block} url="blob:plot" data={{ width: 90, height: 90 }} />,
  );
  expect(screen.getByRole('img', { name: '当前选区原图' })).toBeVisible();
  const table = screen.getByRole('table', { name: '图表数据' });
  expect(within(table).getByRole('columnheader', { name: '试样长度 (mm)' })).toBeVisible();
  expect(within(table).getAllByRole('row')).toHaveLength(4);
  expect(within(table).getByRole('cell', { name: '4' })).toBeVisible();
  rerender(
    <BlockContent
      block={{ ...block, content: '| 试样长度 (mm)\nA | 2\nB | 3\nC | 4' }}
      url="blob:plot"
      data={{ width: 90, height: 90 }}
    />,
  );
  expect(screen.getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual([
    '',
    '试样长度 (mm)',
  ]);
  rerender(
    <BlockContent
      block={{ ...block, content: '长度单位为 mm\n请参考复核记录' }}
      url="blob:plot"
      data={{ width: 90, height: 90 }}
    />,
  );
  expect(screen.queryByRole('table')).toBeNull();
  expect(screen.getByText(/请参考复核记录/).tagName).toBe('PRE');
});
