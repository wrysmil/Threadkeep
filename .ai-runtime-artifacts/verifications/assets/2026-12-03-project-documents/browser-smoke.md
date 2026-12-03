# 项目文档浏览器联调记录

本次验证使用隔离的临时 Vite 输出目录、临时 Gateway 配置和独立 Chrome 进程。所有项目数据由验证夹具创建。

## 动效参考与真实浏览器验证

动效参考 [DesignBookmark Motion](https://designbookmark.com/motion)。参考站以卡片级短位移、透明度、描边和悬停状态为主，未使用大幅度弹跳。项目文档页沿用这一节奏，并复用仓库既有的 160–220ms、单一 ease-out 动效基元。

使用最新生产构建执行 `motion-smoke.mjs`，由独立 Chrome 加隔离 Gateway 打开实际页面，并通过 Chrome DevTools Protocol 读取计算样式：

- 页面区块入场读取为 `motion-fade-in-up`，错峰容器周期 `220ms`。
- 文档目录第二项悬停前后位移分别为 `0px` 和 `2px`，背景色、描边和左侧强调线同步变化。
- 打开文档后详情层动画为 `motion-fade-in-up`，时长 `200ms`。
- 模拟 `prefers-reduced-motion: reduce` 后，页面与详情动画均为 `none`，过渡属性为 `none`，悬停位移回到 `0px`。
- 浏览器运行时异常为 0。

[悬停状态截图](project-documents-motion.png) · [动效验收脚本](motion-smoke.mjs)

## 参考图改版与增删改查复验

使用最新生产构建 `/tmp/zhixu-docs-reference.BNUUcn/dist`，先运行 `browser_fixture.py --dist <目录> --demo`，再以夹具输出的临时地址执行 `PROJECT_DOCUMENTS_BROWSER_URL=<地址> PROJECT_DOCUMENTS_CAPTURE_REFERENCE=1 node .../crud-smoke.mjs`。自动化通过 Chrome DevTools Protocol 执行点击、输入、搜索、预览和保存。

- 20 次项目文档 HTTP 读取返回 200，写入回执依次为 `created`、`updated`、`archived`、`deleted`。
- 新建后来源路径回显，更新后修订号为 2。归档后修订号为 3，编辑入口消失，再切到归档目录可读。切换到另一项目看不到原条目，取消删除无写请求，确认删除后刷新无条目。
- 示例项目显示 4 篇活跃文档、1 篇归档文档，归档切换能打开对应目录。
- 编辑窗口关闭按钮在弹窗内，360 像素视口无横向溢出，浏览器运行时异常 0。
- [桌面项目档案](project-documents-reference-desktop.png) · [编辑弹窗](project-documents-reference-editor.png) · [360 像素详情](project-documents-reference-360.png)

## 已执行

### 最终 UI 版本重跑（2026-12-03）

新 UI 的 8 项 API/交互测试通过：

```bash
cd webui
./node_modules/.bin/vitest run src/tests/api-project-documents.test.ts src/tests/project-documents-view.test.tsx
```

结果为 2 个测试文件、8 个测试通过。

最终隔离生产构建现已通过，输出目录为 `/tmp/zhixu-docs-final.4VTZtx/dist`。Markdown 预览被移入既有懒加载渲染模块后，入口 chunk 守卫通过。

```bash
cd webui
tmp_dir=$(mktemp -d /tmp/zhixu-web-build.XXXXXX)
./node_modules/.bin/tsc -p tsconfig.build.json
./node_modules/.bin/vite build --outDir "$tmp_dir/dist"
```

最终 UI 版本的 TypeScript 检查和 Vite 生产构建均通过。构建仍输出既有 Tailwind ambiguous class、循环 chunk 和大 chunk 警告，无构建错误。

```bash
.venv/bin/python .ai-runtime-artifacts/verifications/assets/2026-12-03-project-documents/browser_fixture.py \
  --dist /tmp/zhixu-docs-final.4VTZtx/dist
```

最终 UI 版本的真实 Gateway fixture 在临时端口 `63461` 启动。Chrome 使用独立 profile 和 `zh-CN` 打开 `#/memory?bootstrapSecret=...`，两个项目为临时目录，未读取真实配置或 sidebar state。

实际交互结果：

- 手动从「选择项目」选择 Project A，页面没有自动替选工作区。
- 点击「新建文档」，填入标题、简介和 Markdown，切换到「预览」后能看到正文 `Project A content.`，点击「保存」后列表、详情和「项目文档已保存」提示均出现。
- 点击「编辑」改正文为 `Project A updated content.`，保存后版本从 1 变为 2，详情读到新正文。
- 点击「归档」后 AlertDialog 显示目标标题和只读说明，确认后活跃列表计数归零，切到「已归档」仍能读取正文和版本 3，编辑动作隐藏。
- 切换 Project B 后没有 Project A 文档。

已生成两种截图：

- [360px 截图](project-documents-360.png)，内容区没有水平溢出，项目选择、状态筛选、新建、刷新、搜索和空状态可见。
- [桌面截图](project-documents-desktop.png)，侧栏、记忆页签、项目筛选和双栏文档区域正常布局。

CDP 读取到 `innerWidth=1280`、`scrollWidth=1280`、`bodyWidth=1280`，浏览器页面错误数组为空。

## 真实浏览器执行入口

1. 用临时 `config.json` 调用 `set_config_path()`，并把两个临时项目写入隔离的 WebUI sidebar state。项目目录必须存在并拥有稳定 `.nanobot/workspace-id`。
2. 使用 `build_gateway_services(..., static_dist_path=tmp_dir / "dist")` 和 `WebSocketChannel` 监听临时 `127.0.0.1` 端口，bootstrap secret 仅为随机临时值。
3. 以 Chrome 独立 profile 打开 `http://127.0.0.1:<port>/#/memory?bootstrapSecret=<secret>`。不得复用用户 Chrome profile，也不读取默认配置或真实 sidebar state。
4. 断言项目文档页显示两个项目。依次执行新建、详情打开、编辑、切换到另一项目、回到原项目、归档，再检查活跃/归档筛选和详情只读状态。
5. 保存 DOM、console 和 Network 结果到本目录。若 WS 超时，使用原 `requestId` 重放并检查只有一个文档版本。

## Agent 联调

真实 Agent 回合由 `tests/webui/test_project_documents_agent_roundtrip.py` 覆盖。浏览器侧已覆盖管理页 → Gateway → Markdown 存储、编辑版本、归档只读和工作区隔离。Chrome 输出没有检测到页面级 smoke 错误，Vite 仅保留既有构建警告。
