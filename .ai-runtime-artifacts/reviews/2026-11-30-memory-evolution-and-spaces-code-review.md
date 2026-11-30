---
artifact: review
route: requesting-code-review
created_at: 2026-11-30
status: complete
scope: 3c897359..720e1e70
verdict: BLOCK
reviewers: 4（后端记忆核心 / 后端接口与安全 / 前端记忆设置与空间 / dsh-mnemon 对齐分析）
skills: [requesting-code-review, code-review-and-quality, security-and-hardening]
---

# 记忆空间、档案、复盘与技能进化代码审查

> 追记（2026-11-30）：P0-1 / P0-2 / P0-3 已在后续 review-fix 中修复（验证见 `.ai-runtime-artifacts/verifications/2026-11-30-memory-p0-fixes-verification-lite.md`）；组 A 数据正确性与安全 P1（1–8）也已修复（验证见 `.ai-runtime-artifacts/verifications/2026-11-30-memory-p1-fixes-verification-lite.md`）。组 C 前端 IA/i18n 已处理（验证见 `.ai-runtime-artifacts/verifications/2026-11-30-memory-group-c-ui-verification-lite.md`）：页签收编为空间/热记忆/档案/对话记录/关系/自进化/技能进化/回测，空间内承接长期信息与工作区展示，支持 `#/memory?tab=` 深链；保存对话框支持热记忆/空间/档案三种目标并记录来源消息与回合；技能条改为跳转记忆中心；合并面板只列启用空间、切换即清空预览且必须预览后才能执行；档案面板补防抖搜索、状态筛选、真实版本历史、来源会话/回合与 Markdown 导出；i18n 补齐 en/zh-CN/zh-TW，其余 7 个 locale 先对齐英文键。组 B（自进化闭环）与 P2 仍未处理；生产构建受 Windows esbuild 临时文件权限限制未完成验证（tsc 通过）。

- 审查范围：`git 3c897359..720e1e70`，4 个提交，56 文件，+9544/−36
- 提交：`7f197d06` 记忆空间/超容转存/手动保存 → `597d13a3` 档案/复盘/建议 → `f52508c3` 技能进化/配对回测/技能条 → `720e1e70` 空间合并与撤销
- 审查方式：4 个独立只读审查 Agent 并行 + Leader 对关键指控逐条复核
- 结论：**BLOCK**。功能面铺得很宽，但存在 3 个 P0（任意文件写、撤销删编辑副本、采纳绕过门禁），以及与 dsh-mnemon 核心闭环的实质性语义差距。

## 1. P0（阻止交付）

### P0-1 技能名路径穿越：可向工作区外任意已有目录写入/覆盖 SKILL.md

- `nanobot/webui/memory_routes.py:545` `_skill_name` 仅 `strip()`，不拒绝 `/`、`\`、`..`、盘符或绝对路径。
- `nanobot/agent/skill_evolution.py:171-179` `skill_dir()` 直接 `Path(workspace)/"skills"/skill_name`；绝对路径会丢弃前缀，`../` 可跳出工作区。
- `nanobot/agent/skill_evolution.py:379-382` `adopt_skill` 只检查 `target.parent.is_dir()` 即 `write_text`。
- 审查员实测：经 `MemorySettingsHandler.handle("memory-skill-adopt", ...)`，payload `{"name": "<任意已有目录>", "content": "PWN"}` 返回 200 并写出 `SKILL.md`；`../../outside` 与绝对路径均成功；`capture_version` 同样可读取工作区外 `SKILL.md`。
- 影响：已认证 WebUI 客户端可在任意可写目录植入/覆盖 `SKILL.md`，污染其他 agent 的技能加载，构成持久化提示注入/破坏；`memory.suggestion.accept` 的技能采纳复用同一写路径。
- 修复：复用既有 `nanobot/webui/skills_api.py` 的技能名校验与 `require_path_within`；白名单 `^[A-Za-z0-9._-]{1,64}$`，`resolve()` 后断言仍在 `<workspace>/skills/` 下。

### P0-2 撤销合并会删除用户编辑过的副本（数据丢失）

- `nanobot/memory/space_merge.py:346-350` 撤销时只比对 `metadata.merge.source_memory_id`，不比对正文 hash/updated_at。
- `nanobot/webui/memory_api.py:799-806` 普通内容编辑只更新 content，`metadata` 原样保留；`repository.update_memory` 不改写 metadata。
- 因此“合并 → 在 UI 编辑副本正文 → 撤销”会静默删除用户编辑内容。现有测试 `tests/memory/test_space_merge.py:161-183` 通过整体替换 metadata 模拟“改过”，恰好绕开了真实编辑路径。
- 影响：正常操作即可丢数据，与代码注释“被用户改过的副本保留”和 spec 增量 4 验收直接矛盾。
- 修复：合并账本记录副本内容 hash；撤销只删 hash 未变的副本，冲突项保留并在回执返回 `conflicts`；补真实编辑路径测试。

### P0-3 技能采纳完全绕过配对回测门禁

- `webui/src/components/settings/memory/SkillsPanel.tsx:294-301` 采纳按钮只判断 `busy` 与候选非空，`report.accepted=false` 时仍可点击；修改候选正文也不清空旧回测结果，可“用 A 回测、采纳 B”。
- `nanobot/webui/memory_api.py:1472-1486` `adopt_skill_payload` 不查询任何回测记录，直接写回 `SKILL.md`。
- `nanobot/memory/reviews.py:185-200` 技能建议采纳（`EvolutionPanel` 也可触发）同样直接落盘。
- 回测不持久化候选内容 hash / cases hash（`skill_evolution.py:339-355` 落库 `prompt=''`、`checks='[]'`），无法证明“采纳的就是被测内容”；`tests/webui/test_skill_evolution_api.py:101-114` 反而把“无回测可采纳”固化成了测试。
- 影响：spec §6.2/§8 的硬门禁（任一必选失败、缺失评分、基线漂移阻止常规采纳）形同虚设；UI 文案“有回归，已阻止采纳”与行为相反。
- 修复：服务端要求存在与候选内容 hash + 用例 hash + 基线版本一致的 `completed/not-worse` 回测才允许采纳；前端未通过时禁用采纳并在候选变化后清空报告；补“regressed 后不可采纳”的行为测试。

## 2. P1（交付前应修）

### 记忆空间语义

1. **默认空间只在首次创建时回填**：`repository.py:145-180` 的 `ensure_default_space` 命中已存在空间即 early return；抽取链路 `writer._insert`（`writer.py:390-399`）不写 `space_id`，`extractor.py` 构造的 `Memory` 也是空空间。结果：打开过一次记忆中心后，后续所有抽取/自动写入长期停留在 `space_id=''`，默认空间计数与空间筛选漏掉这批数据（spec §2.2）。审查员实测：默认空间已存在后写 3 条抽取式记忆 → `counts={'': 3}`，默认空间筛选为空。
2. **空间条目仍进入热投影**：`lifecycle.py:293-295` 只跳过 `hot_member is False`，不看 `space_id`；`select_user_facts`（`:505-521`）两者都不过滤。`memory_api.create_memory` 选空间时只写 provenance，不置 `hot_member=False`；合并副本 `_copy_memory` 也原样复制 metadata。结果：空间内容占用 `MEMORY.md/USER.md` 预算，停用空间内容仍可能被每轮注入，违反 spec §3/§4“空间条目只经召回进入上下文”。
3. **超容转存预算漏算 pinned，且把分段截断当溢出**：`space_transfer.py:113-141` 只对 `candidates` 调 `fit_hot_facts`，pinned 不参与预算计算；`fit_hot_facts` 同时把 `TOP_K_PER_SECTION=4` 的分段截断项放进 `dropped`。结果：pinned 占满预算时投影已裁掉事实但转存报 `noop`；仅 6 条短事实（MEMORY.md 271 字）也会被移走 2 条，并误写“超出字符上限”注释（spec §4.2）。
4. **合并复制丢失替代关系与系统身份**：`space_merge.py:221-251` 不复制 `superseded_by`、`source_episode_id`、访问历史。被替代的旧条目复制后重新变成“当前有效”可召回事实；升级回填的 core-note 复制成普通记忆后与手工笔记在投影中重复（spec §5 增量 4“关联和权重保留”未达成）。
5. **档案采纳会把整篇正文截断**：`reviews.py:335-339` 在“正文已包含建议内容”时执行 `merged_body = suggestion.content`，把全文替换成建议片段。当前启发式生成器不设置 `target_document_id`，该分支暂不可达；任何接入 LLM 档案增补的生成器会立即触发数据丢失。

### 复盘与回测

6. **复盘没有真实的采集/调度链路**：`reviews.py:381-465` 与 `memory_api.py:1271-1285` 只有手动入口，`EvolutionPanel.tsx:72-97` 让用户手填 decisions/corrections；`loop.py:2672,3159` 只发 `session_turn_persisted` 事件，没有消费者。dsh 的回合采集、轨迹打分、idle/cooldown、watermark、失败回滚、复盘运行表均未实现——这是 dsh 最核心的差异化能力，当前是手工表单 + 启发式建议。
7. **配对回测是“正文包含检查文本”的子串测试**：`memory_api.py:1414-1417` 的 `_static_executor` 把技能正文当作被测回答；`skill_evolution.py:291-302` 只比较用例聚合分与 `baseline_pass`，两个等权检查项互换通过时会被判 `not-worse`；`skill_evolution.py:339-355` 落库不存 prompt/checks 内容、无 cases hash/attempts/provider 记录，事后无法审计。结论不能作为“不更差”的验收证据。
8. **采纳/回退无版本校验、非原子写**：`skill_evolution.py:369-420` 直接 `write_text` 覆盖 `SKILL.md`，不校验页面看到的当前版本/hash；外部编辑会被静默覆盖，写入中途崩溃可损坏文件。spec §6.2 要求“版本校验和原子替换写入”。

### 接口与安全

9. **档案/建议按 ID 跨工作区读写**：`memory_api.py:1091-1098` 的 `_document_or_404`、`reviews.py:127-131/203-278` 的建议读取与采纳均不校验 `workspace_id`；审查员实测共享 DB 的 `ws-b` 服务可读取/更新 `default` 工作区档案并采纳其建议。当前网关固定绑定 `default`，实际暴露面受限；接入多工作区或共享库后即为 IDOR。
10. **技能进化接口常规错误变 500**：`memory_routes.py:123-147` 只捕获 `WebUISettingsError`，`LookupError`/`ValueError`（技能不存在、无用例、无候选）落到传输层兜底 500，前端无法区分 400/404。
11. **采纳建议后 MEMORY.md 实际不刷新**：`reviews.py:366-372` 调用 `refresh_memory_md_sync()` 缺必填参数 `workspace_id`（`lifecycle.py:635` 签名要求），`TypeError` 被 `except` 吞掉只记 warning。执行日志“采纳后刷新投影”与事实不符。
12. **“保存为记忆”无来源、无幂等、无档案目标**：`memory_api.py:647-733` 每次生成新 UUID，不记录 session/turn，无幂等键；`SaveMemoryDialog.tsx:67-89` 只提交 content/type/space，回执无跳转、无“待索引/容量不足”状态。重复提交/重试会产生重复记忆（spec §7.3）。

### 前端信息架构与交互

13. **记忆中心页签未按 spec §7.1 收编**：`MemorySection.tsx:18-26` 页签为「记忆空间 / 项目档案 / 长期信息 / 对话记录 / 关系 / 自进化 / 技能进化」，缺「热记忆」「回测」；默认页虽是记忆空间，但该页只做空间管理，长期信息仍在独立页签，用户进入记忆页默认看不到记忆；无工作区展示、无 URL 深链接。
14. **本回合技能条只显示名称**：`transcript.py:2639-2682` 用 `read_file .../SKILL.md` 启发式判断“技能已加载”，但 always 技能与 `$skill` 显式调用是上下文注入、不产生 `read_file`；反之读取未使用也会被误标。`MessageBubble.tsx:660-673` 仅渲染名称，无“建议 N”、复盘状态、点击跳转与增量更新。
15. **新增界面全部硬编码中文**：`locales/` 下无 `settings.memory.tabSpaces/tabDocuments/tabSkills`、`thread.saveMemory.*`、`thread.turnSkills.*` 等键（Leader 已 grep 证实），所有新面板以 `tx(key, "中文")` 兜底，英文环境实际显示中文。

## 3. 与 dsh-mnemon 的对齐结论

总体判断：**按 dsh 能力语义对齐约 40–50%**；若只按知序 spec 首版“存储 + WebUI 壳”的完成度，约 55–65%。dsh 的核心差异化闭环——轨迹 → 复盘 → 建议 + 考卷 → 草稿 → 配对回测 → 门禁 → 采纳 → 审计——在知序仍以“壳”或未实现为主。

| 能力域 | dsh 行为 | 知序现状 | 对齐度 |
| --- | --- | --- | --- |
| 热记忆投影 | 有界投影（memory 10KB / user 4KB / 条目 8KB / pinned 1536） | 存量 1500/1200 字符投影，本次复用 | 部分 |
| 项目档案 | 版本/容量/LRU/原子写/词法检索/归档冷引用 | SQLite CRUD + 版本 + 归档恢复 + LIKE + 导出；无容量/LRU/冷引用/召回注入 | 部分（名义） |
| 记忆空间 | capability、每空间库/provider、检索前过滤 | 单 SQLite 逻辑容器、启停、召回过滤 | 部分（基础语义对齐） |
| 联合召回 | RRF + strict-v1 分档 + 部分结果 | 存量 RRF 复用；无分档/部分结果/来源字段；过滤在 top-N 之后 | 部分 |
| 空间合并 | 全量搬运、计数校验后才停用源、源永不删除 | 复制 + 指纹幂等 + SQLite 账本 + 撤销；无关系/权重/停用源/冲突报告 | 部分 |
| 轨迹复盘 | turn/end 采集 + 打分 + idle/cooldown 调度 | 未实现；仅手动表单 + 启发式建议 | 未实现 |
| 建议与草稿 | 建议含 confidence/cases；草稿带 base hash/乐观并发 | 有建议表与去重；无 case/draft/base hash/置信阈值/过期 | 名义 |
| 配对回测 | 模拟执行 + LLM judge；must 权重 2；固定 cases hash | 子串内容断言；must 权重与 not-worse 算法对齐；无 case 落库/hash/逐 check 退化检测 | 部分（名义） |
| 自动采纳/额度 | 默认关、每日 2、3 次 attempt、审计 | 未实现（首版人工采纳是刻意简化），且人工路径也无门禁 | 未实现 |
| 审计账本 | 单 JSON 账本（本次建议改 SQLite） | 有 SQLite 表；无统一 append-only 账本/操作者/报告关联 | 部分（结构优于 dsh） |
| 归档可逆 | dsh 不可逆（本次建议改） | 归档⇄恢复带 `expected_version` 与版本快照 | 对齐（超出 dsh） |

拆解 §8.5“值得改的四处”：归档可逆 ✅；SQLite 账本部分 ✅；确定性断言 ❌；绝对阈值 ❌。

**真对齐**：空间容器/默认归属/停用的基础语义；空间合并“复制 + 指纹幂等 + 保留源 + 账本撤销”；存量 RRF 复用；归档可逆；must 权重评分与 not-worse 算法。

**名义对齐**（有表/有接口、语义弱）：项目档案（CRUD Wiki，不是“容量 + LRU + 冷引用 + 每轮注入”的项目记忆）；复盘（手工表单）；建议（无 case/draft）；配对回测（子串测试）；聊天技能条（`read_file` 启发式）；审计（有表无账本语义）。

**完全没做**：轨迹采集/打分/水位线/空闲调度；复盘生成 case 与结构化 outcome/annotations；草稿与 base hash；自动采纳/每日额度/退化重写；档案容量/LRU/冷引用/召回接入；strict-v1 分档与部分结果；空间合并关系/权重/停用源/冲突报告；页签深链接；保存记忆的来源与幂等。

## 4. spec 增量验收核对

| 增量 | 验收场景 | 结论 |
| --- | --- | --- |
| 1a | 旧数据可见范围一致 | 满足（首次建默认空间回填） |
| 1a | 工作区隔离 | 部分（空间路径校验；档案/建议按 ID 无校验） |
| 1a | 保存回执跳转正确记录 | 不满足（回执无跳转） |
| 1b | 超容后新会话能召回 | 部分（仅手动“立即整理”，无自动触发） |
| 1b | 事务失败/重启不丢不重 | 满足（原地更新 + 单事务） |
| 1b | 索引故障可重试 | 不满足（`index_state='pending'` 无消费者） |
| 1b | 页签深链接可还原 | 不满足 |
| 1b | 记忆菜单收编 | 部分（默认页切换；长期信息未并入） |
| 2 | 决策入档后按项目检索 | 部分（仅 WebUI LIKE，未进 agent 召回） |
| 2 | 档案版本/来源/归档可追溯 | 部分（版本与归档有；来源字段 UI 不写） |
| 2 | 版本冲突可重新审阅 | 部分（API 409；UI 不重载；复盘采纳不传 expected version） |
| 2 | 停用复盘不再消费 | 不满足（无复盘开关/自动消费者） |
| 3 | 单条/多条建议准确跳转 | 不满足 |
| 3 | 未加载技能不标为已使用 | 不满足（`read_file` 启发式双向误报） |
| 3 | 必选失败/缺失评分/基线漂移阻止采纳 | 不满足（P0-3） |
| 3 | 通过后可发布并回退 | 部分（有回退；无通过凭据/版本校验） |
| 4 | 预览与执行统计一致 | 部分（共用函数；无预览 token，dry-run 标 `applied`） |
| 4 | 导入失败可重试、源可读 | 满足（只复制、单事务） |
| 4 | 关联和权重保留 | 不满足（无关系表/权重模型） |
| 4 | 撤销遇后续修改保留并报告冲突 | 不满足（P0-2） |

> spec §8 的状态表已过期：1a/1b 写“已实现”但存在上述缺口；2/3/4 写“未实现”但已有存储/UI 壳。不能作为交付完成凭据。

## 5. 前端记忆设置与记忆空间专项

- **页签结构**：`MemorySection.tsx` 已有空间/档案/长期信息/对话记录/关系/自进化/技能进化，但缺热记忆与回测；默认页“记忆空间”没有记忆列表，空间只作为 `MemoryListView` 的筛选条件，未完成 spec §7.1 的“空间内长期信息列表”。
- **空间面板**：新建/重命名/启停/计数/整理热记忆/合并可用；但重命名不支持 Enter/Esc；`busyId` 单值导致连续操作并发；加载失败被静默清空；无索引状态显示。
- **空间合并**：预览/执行/历史/撤销可用；但可跳过预览直接执行；切换源/目标不清空旧预览；目标下拉不过滤停用空间；预览只有 created/deduped 计数，无冲突/关系/索引影响；撤销后只显示删除数，无冲突报告。
- **保存为记忆**：可编辑内容、选空间、失败保留草稿、运行中消息隐藏入口；但缺热记忆/档案目标、来源回合、幂等回执、待索引/容量状态、记录跳转。
- **项目档案**：新建/搜索/编辑/归档恢复可用；但无版本历史渲染（只显示“共 N 个版本”并本地伪造新版本）、无状态/类别筛选、无来源链接、无导出入口；搜索逐键发请求且无取消/序号保护，存在旧响应覆盖新结果的竞态。
- **自进化**：只支持手填证据生成建议与采纳/拒绝；无复盘历史、证据链接、差异、用例、回测；`target_kind` 类型缺 `skill`，技能建议会原样显示 `skill` 并可绕过 SkillsPanel 直接采纳。
- **技能进化**：版本快照/回退/候选/回测/采纳齐全；但未说明执行器是“内容断言”、不展示逐题 pass/fail、历史只在本次操作后存在（重新进入页面丢失）、采纳不校验回测结论。
- **技能回合条**：仅名称 chip，无状态/建议/跳转；后端顶层 `turn_skills` 无人消费，`UIMessage.skills` 用类型断言读取。
- **i18n**：所有新文案未入 locale，英文环境显示中文。

## 6. 值得肯定的部分

- schema 迁移 v4→v7 对旧库幂等，审查员构造 v3 旧库连续两次 `init_schema()` 成功；新增表与索引清晰。
- 转存/合并/采纳写路径均为单事务提交，异常路径回滚；无 SQL 字符串拼接注入；空间计数由 `GROUP BY` 派生，删除不会漂移。
- 路由/动作/WS/mutation 四张表新增部分完全一致（25 路径 ↔ 25 action，17 条写路径全部进白名单），未发现遗漏或过宽。
- 归档可逆、空间合并账本撤销、must 权重评分与 not-worse 判定属于真实实现，部分超出 dsh。
- 定向测试全绿：后端 75 + 33 + 36 passed，前端 80 + 69 passed——但绿测试不能证明上述语义缺口不存在，多个测试恰好绕开了真实路径（P0-2、P0-3）。

## 7. 建议修复顺序

1. **P0-1** 技能名白名单 + containment（安全，改动小，优先）。
2. **P0-2** 撤销按内容 hash 判断 + 冲突报告（数据丢失）。
3. **P0-3** 服务端采纳门禁 + 候选/cases hash 绑定 + 前端禁用（spec 硬门禁）。
4. **P1 空间语义组**：默认空间幂等回填、空间写入置 `hot_member=False`、转存预算含 pinned、合并保留替代关系。
5. **P1 复盘/回测组**：版本校验与原子写、回测证据落库、投影刷新签名、错误码映射、保存幂等。
6. **P1 安全组**：档案/建议工作区强制校验。
7. **P1 前端组**：记忆中心 IA 收编与深链接、技能条状态/建议、i18n。
8. **P2**：索引 pending 消费者、停用空间过滤前置、档案检索语义、列表分页/裁剪、测试补边界。

## 8. 验证证据

- 定向 pytest：`tests/memory` + `tests/agent/test_skill_evolution.py` 75 passed；`tests/webui` 相关 33 passed；接口层 36 passed。
- 定向 vitest：记忆相关 6 文件 69–80 passed。
- 动态探针（临时目录，未改仓库）：路径穿越写入 200、跨工作区档案读取/更新、跨工作区建议采纳、空间条目进入 `select_core_facts`、默认空间不回填、pinned 占满预算时转存 `noop`、合并后编辑副本被撤销删除、档案采纳正文截断、`_refresh_projection` TypeError。
- Leader 复核：P0-1/P0-2/P0-3、空间热投影、默认空间回填、转存预算、档案截断、投影刷新签名、i18n 缺失均在代码中逐条定位确认。

## Next

- 修复 P0（1–3），再按 P1 分组开 review-fix WU；修复后重跑定向测试并补边界测试。
- 更新 spec §8 状态表，区分“已实现/部分/未实现”，避免继续作为完成凭据。
