# 项目文档浏览器联调记录

本次验证使用隔离的临时 Vite 输出目录，未覆盖 `nanobot/web/dist`。浏览器为独立 Chrome 进程，工作区和配置应由调用者指向临时目录。当前记录先锁定前端可运行证据和浏览器联调入口，Gateway 真实数据流程待后端测试与临时配置装配完成后补录。

## 已执行

```bash
cd webui
./node_modules/.bin/vitest run src/tests/api-project-documents.test.ts src/tests/project-documents-view.test.tsx
```

结果为 2 个测试文件、4 个测试通过。测试覆盖认证 HTTP URL 编码、WebSocket action 和版本字段，以及项目选择后列表加载和详情占位。

```bash
cd webui
tmp_dir=$(mktemp -d /tmp/zhixu-web-build.XXXXXX)
./node_modules/.bin/tsc -p tsconfig.build.json
./node_modules/.bin/vite build --outDir "$tmp_dir/dist"
```

结果为 TypeScript 构建通过，Vite 生产构建通过。Vite 输出了既有的 chunk 体积和 Tailwind ambiguous class 警告，无构建错误。

```bash
python .ai-runtime-artifacts/verifications/assets/2026-12-03-project-documents/browser_fixture.py \
  --dist /tmp/zhixu-web-build.flxMvF/dist
```

真实 Gateway fixture 已启动并监听临时端口 `60512`。它使用临时配置、临时 sidebar state、两个临时项目和随机 bootstrap secret。Chrome 独立 profile 打开了 `#/memory`，页面实际渲染出「项目文档」、Project A、Project B、Active、Archived、New 和空列表。

通过 Chrome DevTools Protocol 实际执行了以下交互：

- 切换到 Project A，新建 `Gateway guide`，保存后页面显示标题、简介和「已保存」。
- 切换到 Project B，列表不显示 Project A 文档，返回 Project A 后文档重新可见。
- 打开 Project A 文档，进入编辑器并确认页面提供 Edit、Preview、Archive、Save 操作。
- 提交 Archive 后切到 Archived 筛选，文档仍可打开，满足归档记录保留和筛选可见性。
- 刷新页面后无页面级 smoke 错误，重新进入记忆中心可见运行时记忆页。

本次 fixture 输出的两个项目稳定 ID 为 `c242d686b7b71a32ee63ebca2d4fcf58` 和 `6f2d4540cd83ce6f9143e3fa18600340`。端口和 secret 每次运行都会变化，未写入配置库。

## 真实浏览器执行入口

1. 用临时 `config.json` 调用 `set_config_path()`，并把两个临时项目写入隔离的 WebUI sidebar state。项目目录必须存在并拥有稳定 `.nanobot/workspace-id`。
2. 使用 `build_gateway_services(..., static_dist_path=tmp_dir / "dist")` 和 `WebSocketChannel` 监听临时 `127.0.0.1` 端口，bootstrap secret 仅为随机临时值。
3. 以 Chrome 独立 profile 打开 `http://127.0.0.1:<port>/#/memory?bootstrapSecret=<secret>`。不得复用用户 Chrome profile，也不读取默认配置或真实 sidebar state。
4. 断言项目文档页显示两个项目。依次执行新建、详情打开、编辑、切换到另一项目、回到原项目、归档，再检查活跃/归档筛选和详情只读状态。
5. 保存 DOM、console 和 Network 结果到本目录。若 WS 超时，使用原 `requestId` 重放并检查只有一个文档版本。

## 尚未执行

尚未通过真实 Agent 模型回合验证 `document_search` → `document_create` 的「同轮一次搜索」门禁，当前浏览器流程覆盖的是管理页 → Gateway → Markdown 存储和工作区隔离。Chrome 输出没有检测到页面级 smoke 错误，Vite 构建警告仍为既有 chunk 体积和 Tailwind ambiguous class 警告。
