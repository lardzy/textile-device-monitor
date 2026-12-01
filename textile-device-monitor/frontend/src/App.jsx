import { BrowserRouter as Router, Routes, Route, useLocation, useNavigate } from 'react-router-dom';
import { Button, Grid, Layout, Menu, Spin } from 'antd';
import { MenuOutlined, MonitorOutlined, HistoryOutlined, BarChartOutlined, SettingOutlined, ToolOutlined, ScanOutlined, PieChartOutlined, ApartmentOutlined } from '@ant-design/icons';
import wsClient from './websocket/client';
import { lazy, Suspense, useEffect, useState } from 'react';
import {
  ExecutionAdminRoute,
  ExecutionAuthShell,
  ExecutionProtectedRoute,
} from './pages/execution/ExecutionAuthContext';

const DeviceMonitor = lazy(() => import('./pages/DeviceMonitor'));
const HistoryQuery = lazy(() => import('./pages/HistoryQuery'));
const Statistics = lazy(() => import('./pages/Statistics'));
const DeviceManagement = lazy(() => import('./pages/DeviceManagement'));
const ResultsTable = lazy(() => import('./pages/ResultsTable'));
const ResultsImages = lazy(() => import('./pages/ResultsImages'));
const OcrTool = lazy(() => import('./pages/OcrTool'));
const AreaShell = lazy(() => import('./pages/area/AreaShell'));
const AreaStartRecognition = lazy(() => import('./pages/area/AreaStartRecognition'));
const AreaTaskCenter = lazy(() => import('./pages/area/AreaTaskCenter'));
const AreaFolders = lazy(() => import('./pages/area/AreaFolders'));
const AreaSettings = lazy(() => import('./pages/area/AreaSettings'));
const AreaJobWorkspace = lazy(() => import('./pages/area/AreaJobWorkspace'));
const ExecutionLogin = lazy(() => import('./pages/execution/ExecutionLogin'));
const ExecutionCatalog = lazy(() => import('./pages/execution/ExecutionCatalog'));
const ExecutionRunPreparation = lazy(() => import('./pages/execution/ExecutionRunPreparation'));
const ExecutionRunHistory = lazy(() => import('./pages/execution/ExecutionRunHistory'));
const ExecutionRunWorkspace = lazy(() => import('./pages/execution/ExecutionRunWorkspace'));
const ExecutionTaskInbox = lazy(() => import('./pages/execution/ExecutionTaskInbox'));
const ExecutionWorkflowAdmin = lazy(() => import('./pages/execution/ExecutionWorkflowAdmin'));
const ExecutionWorkflowV2Designer = lazy(() => import('./pages/execution/ExecutionWorkflowV2Designer'));
const ExecutionWorkflowReleaseManager = lazy(() => import('./pages/execution/ExecutionWorkflowReleaseManager'));
const ExecutionSettings = lazy(() => import('./pages/execution/ExecutionSettings'));

const { Header, Content, Sider } = Layout;

const menuItems = [
  { key: 'monitor', icon: <MonitorOutlined />, label: '设备监控', path: '/' },
  { key: 'execution', icon: <ApartmentOutlined />, label: '执行系统', path: '/execution' },
  { key: 'area', icon: <PieChartOutlined />, label: '面积识别', path: '/tools/area' },
  { key: 'history', icon: <HistoryOutlined />, label: '历史记录', path: '/history' },
  { key: 'statistics', icon: <BarChartOutlined />, label: '数据统计', path: '/statistics' },
  { key: 'management', icon: <SettingOutlined />, label: '设备管理', path: '/management' },
  {
    key: 'tools',
    icon: <ToolOutlined />,
    label: '效率工具',
    children: [
      { key: 'tools-ocr', icon: <ScanOutlined />, label: 'OCR识别', path: '/tools/ocr' },
    ],
  },
];

const flattenMenuItems = (items) =>
  items.flatMap(item => (item.children ? flattenMenuItems(item.children) : [item]));

const leafMenuItems = flattenMenuItems(menuItems).filter(item => Boolean(item.path));

const findMenuItemByPath = (pathname) => {
  const exactMatch = leafMenuItems.find(item => item.path === pathname);
  if (exactMatch) {
    return exactMatch;
  }
  return leafMenuItems
    .filter(item => item.path !== '/')
    .sort((a, b) => b.path.length - a.path.length)
    .find(item => pathname.startsWith(item.path)) || null;
};

const AppRoutes = ({ ocrNavigation }) => (
  <Suspense
    fallback={(
      <div style={{ display: 'flex', minHeight: 240, alignItems: 'center', justifyContent: 'center' }}>
        <Spin size="large" />
      </div>
    )}
  >
    <Routes>
      <Route path="/" element={<DeviceMonitor />} />
      <Route path="/history" element={<HistoryQuery />} />
      <Route path="/statistics" element={<Statistics />} />
      <Route path="/management" element={<DeviceManagement />} />
      <Route path="/tools/ocr" element={<OcrTool navigationToggle={ocrNavigation} />} />
      <Route path="/tools/area" element={<AreaShell />}>
        <Route index element={<AreaStartRecognition />} />
        <Route path="tasks" element={<AreaTaskCenter />} />
        <Route path="folders" element={<AreaFolders />} />
        <Route path="settings" element={<AreaSettings />} />
        <Route path="jobs/:jobId" element={<AreaJobWorkspace />} />
      </Route>
      <Route path="/results/table" element={<ResultsTable />} />
      <Route path="/results/images" element={<ResultsImages />} />
      <Route path="/execution" element={<ExecutionAuthShell />}>
        <Route path="login" element={<ExecutionLogin />} />
        <Route element={<ExecutionProtectedRoute />}>
          <Route index element={<ExecutionCatalog />} />
          <Route path="tasks" element={<ExecutionTaskInbox />} />
          <Route path="tasks/:taskId" element={<ExecutionTaskInbox />} />
          <Route path="workflows/:workflowId/start" element={<ExecutionRunPreparation />} />
          <Route path="runs" element={<ExecutionRunHistory />} />
          <Route path="runs/:runId" element={<ExecutionRunWorkspace />} />
          <Route path="settings" element={<ExecutionSettings />} />
          <Route element={<ExecutionAdminRoute />}>
            <Route path="admin" element={<ExecutionWorkflowAdmin />} />
            <Route path="admin/workflows/:workflowId" element={<ExecutionWorkflowV2Designer />} />
            <Route path="admin/designer" element={<ExecutionWorkflowV2Designer />} />
            <Route path="admin/designer/workflows/:workflowId" element={<ExecutionWorkflowV2Designer />} />
            <Route path="admin/designer/:releaseId" element={<ExecutionWorkflowV2Designer />} />
            <Route path="admin/releases" element={<ExecutionWorkflowReleaseManager />} />
            <Route path="admin/releases/:releaseId" element={<ExecutionWorkflowReleaseManager />} />
          </Route>
        </Route>
      </Route>
    </Routes>
  </Suspense>
);

function AppLayout() {
  const [menuCollapsed, setMenuCollapsed] = useState(false);
  const [mobileMonitorCollapsed, setMobileMonitorCollapsed] = useState(true);
  const navigate = useNavigate();
  const location = useLocation();
  const screens = Grid.useBreakpoint();
  const isOcrWorkspace = location.pathname === '/tools/ocr';
  const mobileOcr = isOcrWorkspace && screens.xs;
  const compactMonitor = (location.pathname === '/' || isOcrWorkspace) && screens.xs;
  const collapsed = compactMonitor ? mobileMonitorCollapsed : menuCollapsed;

  const selectedMenuItem = findMenuItemByPath(location.pathname);
  const selectedKey = selectedMenuItem?.key || 'monitor';
  const currentTitle = selectedMenuItem?.label || '纺织品检测系统';
  const isResults = location.pathname.startsWith('/results');
  const isAreaWorkspace = location.pathname.startsWith('/tools/area/jobs/');
  const isExecution = location.pathname.startsWith('/execution');
  const isExecutionWorkspace = location.pathname.startsWith('/execution/runs/')
    || (
      location.pathname.startsWith('/execution/workflows/')
      && location.pathname.endsWith('/start')
    )
    || location.pathname.startsWith('/execution/admin/workflows/');

  useEffect(() => {
    const baseUrl = import.meta.env.VITE_WS_URL;
    const wsUrl = baseUrl
      || `${window.location.protocol === 'https:' ? 'wss' : 'ws'}://${window.location.host}/ws`;
    wsClient.connect(wsUrl);

    return () => {
      wsClient.disconnect();
    };
  }, []);

  const handleMenuClick = ({ key }) => {
    const target = leafMenuItems.find(item => item.key === key);
    if (target) {
      if (compactMonitor) setMobileMonitorCollapsed(true);
      navigate(target.path);
    }
  };

  if (isResults) {
    return (
      <Layout style={{ minHeight: '100vh' }}>
        <Content style={{ margin: '16px', padding: 16, background: '#fff', borderRadius: '8px' }}>
          <AppRoutes />
        </Content>
      </Layout>
    );
  }

  return (
    <Layout style={{ minHeight: '100vh' }}>
      <Sider
        id="system-navigation"
        trigger={mobileOcr ? null : undefined}
        collapsible
        collapsed={collapsed}
        collapsedWidth={compactMonitor ? 0 : 80}
        onCollapse={compactMonitor ? setMobileMonitorCollapsed : setMenuCollapsed}
        theme="dark"
      >
        <div style={{ padding: '16px', color: 'white', textAlign: 'center', fontSize: '18px', fontWeight: 'bold' }}>
          {collapsed ? '检测' : '纺织品检测系统'}
        </div>
        <Menu
          theme="dark"
          mode="inline"
          selectedKeys={[selectedKey]}
          items={menuItems}
          onClick={handleMenuClick}
        />
      </Sider>
      <Layout>
        {!isExecution && !isOcrWorkspace && (
          <Header style={{ background: '#fff', display: 'flex', alignItems: 'center', padding: '0 24px', boxShadow: '0 2px 8px rgba(0,0,0,0.1)' }}>
            <h2 style={{ margin: 0 }}>{currentTitle}</h2>
          </Header>
        )}
        <Content style={isOcrWorkspace
          ? { margin: 0, minWidth: 0, padding: compactMonitor ? '18px 12px' : '24px', background: '#f3f6f8' }
          : isAreaWorkspace
          ? { margin: 0, padding: 0, background: '#f4f5f7', minWidth: 0, overflow: 'hidden' }
          : isExecution
            ? { margin: 0, padding: 0, background: '#f4f7fb', minWidth: 0, overflow: isExecutionWorkspace ? 'hidden' : 'auto' }
            : { margin: compactMonitor ? 8 : '24px 16px', padding: compactMonitor ? 8 : 24, background: '#fff', borderRadius: '8px', minWidth: 0 }}>
          <AppRoutes ocrNavigation={mobileOcr ? (
            <Button
              aria-label={collapsed ? '打开系统导航' : '收起系统导航'}
              aria-expanded={!collapsed}
              aria-controls="system-navigation"
              icon={<MenuOutlined />}
              onClick={() => setMobileMonitorCollapsed(value => !value)}
            />
          ) : undefined} />
        </Content>
      </Layout>
    </Layout>
  );
}

function App() {
  return (
    <Router>
      <AppLayout />
    </Router>
  );
}

export default App;
