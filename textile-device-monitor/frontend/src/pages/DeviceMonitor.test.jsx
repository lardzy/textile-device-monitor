import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { deviceApi } from '../api/devices';
import { queueApi } from '../api/queue';
import wsClient from '../websocket/client';
import DeviceMonitor from './DeviceMonitor';

vi.mock('../api/devices', () => ({ deviceApi: { getAll: vi.fn() } }));
vi.mock('../api/queue', () => ({ queueApi: { getByDevice: vi.fn() } }));

afterEach(() => vi.unstubAllGlobals());

it('在排队表下显示最近动态，刷新保持展开状态和输入焦点，切换设备清除旧日志', async () => {
  const user = userEvent.setup();
  vi.stubGlobal('localStorage', jsdom.window.localStorage);
  localStorage.setItem('queue_user_id', 'test-browser');
  deviceApi.getAll.mockResolvedValue([
    { id: 1, name: '设备甲', status: 'idle' },
    { id: 2, name: '设备乙', status: 'idle' },
  ]);
  const logs = [
    { id: 1, change_time: '2026-12-01T01:00:00Z', change_type: 'complete', changed_by: '检验员甲', changed_by_id: 'test-browser' },
    { id: 2, change_time: '2026-12-01T02:00:00Z', change_type: 'timeout_shift', remark: '等待时间超限，已顺延' },
  ];
  queueApi.getByDevice.mockImplementation(async id => ({ queue: [], logs: id === 1 ? logs : [] }));

  render(<DeviceMonitor />);
  const preview = await screen.findByText('10:00:00 · 系统 · 等待时间超限，已顺延');
  const summary = preview.closest('summary');
  const details = summary.parentElement;
  expect(details.previousElementSibling).toHaveClass('monitor-queue-table');
  expect(details.open).toBe(false);

  await user.click(summary);
  const rows = within(details).getAllByRole('listitem');
  expect(rows[0]).toHaveTextContent('等待时间超限，已顺延');
  expect(rows[1]).toHaveTextContent('检验员甲本人');
  const inspector = screen.getByPlaceholderText('输入姓名');
  await user.click(inspector);
  logs.push({ id: 3, change_time: '2026-12-01T03:00:00Z', change_type: 'leave', changed_by: '检验员乙' });
  await act(async () => { wsClient.handlers.queue_update({ device_id: 1, action: 'leave' }); });
  expect(within(summary).getByText('最近 3 条')).toBeInTheDocument();
  expect(within(details).getAllByRole('listitem')[0]).toHaveTextContent('离开排队');
  expect(details.open).toBe(true);
  expect(inspector).toHaveFocus();

  await user.click(screen.getByRole('button', { name: /选择设备 设备乙/ }));
  expect(await screen.findByText('今日暂无动态')).toBeVisible();
  expect(screen.queryByText('等待时间超限，已顺延')).not.toBeInTheDocument();
});
