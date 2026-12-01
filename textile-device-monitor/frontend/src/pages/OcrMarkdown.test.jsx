import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import OcrMarkdown from './OcrMarkdown';

describe('OCR result Markdown', () => {
  it('allows an embedded JPEG preview only on image sources', () => {
    const jpeg = 'data:image/jpeg;base64,/9j/2Q==';
    const svg = 'data:image/svg+xml;base64,PHN2Zz4=';
    const md = ['![插图](' + jpeg + ')', '图1 建筑外观', '[外链](' + jpeg + ')', '![其他](' + svg + ')'].join('\n\n');
    const { container } = render(<OcrMarkdown>{md}</OcrMarkdown>);
    expect(screen.getByAltText('插图')).toHaveAttribute('src', jpeg);
    expect(screen.getByText('图1 建筑外观')).toBeInTheDocument();
    expect(container.querySelector('a')).not.toHaveAttribute('href', jpeg);
    expect(screen.getByAltText('其他')).not.toHaveAttribute('src', svg);
  });

  it('renders merged HTML tables between text blocks and copies only recognized cell text', () => {
    const markup = [
      '表前',
      '<div align="center"><table onclick="danger()"><tr><th rowspan="2">项目</th><th colspan="2">指标</th></tr>',
      '<tr><td><b>甲</b><img src="https://invalid.invalid/hidden" onerror="danger()" /></td>',
      '<td>乙<br/>含量<script>danger()</script></td></tr></table></div>',
      '',
      '表后',
    ].join('\n');
    const { container } = render(<OcrMarkdown>{markup}</OcrMarkdown>);
    const table = screen.getByRole('table');
    expect(within(table).getByRole('columnheader', { name: '指标' })).toHaveAttribute('colspan', '2');
    expect(within(table).getByRole('columnheader', { name: '项目' })).toHaveAttribute('rowspan', '2');
    expect(within(table).getByText('乙 含量')).toHaveTextContent('乙 含量');
    expect(screen.getByText('表前')).toBeInTheDocument();
    expect(screen.getByText('表后')).toBeInTheDocument();
    expect(container.querySelector('script,img,[onclick],[onerror]')).toBeNull();
    expect(container.textContent).not.toContain('danger()');
  });

  it('preserves recognized text when a span is invalid', () => {
    render(<OcrMarkdown>{'<table><tr><td colspan="9999">异常单元格</td></tr></table>'}</OcrMarkdown>);
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.getByText('异常单元格')).toBeInTheDocument();
  });

  it('keeps existing GFM tables and fenced HTML examples', () => {
    render(<OcrMarkdown>{'|字段|值|\n|---|---|\n|编号|3|\n\n```html\n<table>样例</table>\n```'}</OcrMarkdown>);
    expect(screen.getAllByRole('table')).toHaveLength(1);
    expect(screen.getByText('编号')).toBeInTheDocument();
    expect(screen.getByText('<table>样例</table>')).toBeInTheDocument();
  });
});
