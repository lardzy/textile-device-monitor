import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ocrApi } from '../api/ocr';
import OcrTool from './OcrTool';

vi.mock('../api/ocr', () => ({
  ocrApi: { getStatus: vi.fn(), listBatches: vi.fn(async () => ({ items: [] })) },
}));

describe('OCR service availability', () => {
  it.each([
    ['disabled', 'OCR 服务未启用'],
    ['loading', 'OCR 模型正在加载，准备好后即可提交。'],
    ['error', 'OCR 模型初始化失败，请检查服务日志。'],
  ])('explains %s before accepting a job', async (status, message) => {
    ocrApi.getStatus.mockResolvedValue({ status });
    render(<OcrTool />);
    expect(await screen.findByText(message)).toBeVisible();
    expect(screen.queryByRole('button', { name: /提交识别/ })).not.toBeInTheDocument();
    expect(await screen.findByText('暂无识别记录')).toBeVisible();
    URL.createObjectURL = vi.fn(() => 'blob:test');
    URL.revokeObjectURL = vi.fn();
    fireEvent.change(screen.getByLabelText('上传文件'), {
      target: { files: [new File(['sample'], '样本.jpg')] },
    });
    expect(screen.getByRole('button', { name: /提交识别/ })).toBeDisabled();
  });
});
