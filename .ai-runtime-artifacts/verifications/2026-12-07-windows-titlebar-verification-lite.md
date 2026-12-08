# Windows 桌面标题栏验证

## 改动

- 左侧放置侧栏开关和 Threadkeep 标识，中间留出窗口拖动区。
- 首页工作区按钮与系统窗口按钮以细线分隔，正文紧接标题栏。

## 验证结果

- `bun run build` 通过。构建输出了 Browserslist 数据过期、Tailwind 类名歧义、循环分块和包体积提示。
- `bun run test src/tests/app-layout.test.tsx -t 'Windows title bar|macOS title bar|native host|native settings|start dock'` 通过，5 项测试。将 `TEMP` 和 `TMP` 指向工作区内的验证临时目录后运行。
- 网关返回新构建的入口和脚本，HTTP 状态均为 200。刷新 Windows 桌面窗口并检查实际渲染，截图显示左侧开关与标识、右侧工作区操作与系统按钮分隔。
- [Windows 桌面标题栏实拍](2026-12-07-windows-titlebar.png)
