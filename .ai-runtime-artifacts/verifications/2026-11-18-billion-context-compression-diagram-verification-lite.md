# Verification（lite）· billion-context 压缩原理图与原理梳理

- 路由：**Tier 1（Leader 直做）**，未改任何业务代码，只新增 `.ai-runtime-artifacts/` 只读研究产物。
- 日期：2026-11-18｜请求：User said (m00043)「帮我总结下 billion-context 的压缩原理，画个架构图，我希望可以看到包括整理的流程，参考图片画下架构图」。

## 1. 变更清单

| 文件 | 说明 |
| --- | --- |
| `.ai-runtime-artifacts/research/2026-11-18-billion-context-compression-principle.md` | 文字版原理梳理（含 `$PKG/README.zh-CN.md:<行>` 与论文/fig1 证据锚点） |
| `.ai-runtime-artifacts/research/2026-11-18-billion-context-compression-architecture/diagram.html` | 图示源（自包含 HTML/CSS，无外部依赖） |
| `.ai-runtime-artifacts/research/2026-11-18-billion-context-compression-architecture/diagram.png` | 交付图（Chrome headless @2x 栅格化 + 内容 bbox 自动裁边） |
| `.ai-runtime-artifacts/research/2026-11-18-billion-context-compression-architecture/diagram-plain.html` | **大白话版**图示源（用户说「太复杂了，先用大白话告诉我大致流程」后的追加产物） |
| `.ai-runtime-artifacts/research/2026-11-18-billion-context-compression-architecture/diagram-plain.png` | 大白话版交付图：六步流程 + 四个工具 + 「桌上/柜子」比喻 + 两组数据案例 |

未新增/修改仓库代码；未触碰 `docs/`、项目根。

## 2. 验收命令与输出

```bash
# 栅格化（可复现）
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new --disable-gpu \
  --hide-scrollbars --force-device-scale-factor=2 --screenshot=raw.png \
  --window-size=1400,1500 "file://$PWD/diagram.html"
# 裁边（Pillow：以背景色差集 bbox + 26px pad）
python3 -c "..."   # 见本轮执行记录：raw.png -> diagram.png
```

| 断言 | 结果 | 证据 |
| --- | --- | --- |
| 源文件自包含（无外链资源） | ✅ 0 处 | `grep -cE "https?://\|<img\|@import" diagram.html` → `0` |
| 图确实由 Chrome 渲染（非手工拼图） | ✅ | 渲染日志 `written to file`；PNG 尺寸随内容变化 |
| 2x 栅格化与画布尺寸 | ✅ 2764×2634（CSS 1382×1317） | `PIL.Image.size` |
| 关键术语在源内可检索 | ✅ | `折叠布局`×4 · `tier-1`/`tier-3` 各×2、`tier-2`×3（含 `tier-2+3`）· `nudgeGrowthTokens`×2 · `preflight`×1 · `GRAND`/`FOLD`/`LINE` 各×1 · `derivedFrom`×2 · `存活块`×2 · `assign-refs`×1 · `render-refs`×1 |
| 中文字形无豆腐块 | ✅ | 冒烟 `t.html` + 成图人工目检（Hiragino Sans GB / STHeiti 命中） |
| 图示与参考图版式一致 | ✅ | 目检：左上标题 + 右上品牌、左侧竖排深蓝窄带（场景 / 主流程 / 折叠布局 / 工具 / 知识）、顶部 4 列绿色表头白卡、中部浅蓝大容器（左→右流程 + 右侧蓝色依据栏 + 紫色决策框 + 灰色工具框 + 菱形判定 + 回流）、底部工具/知识两组白卡配蓝条 |

指纹（sha256 前 16 位，源码复核补丁后重渲染）：`diagram.html=ba7d2141dbba3977` · `diagram.png=0ae0a4fa9c3cfb88`（改动源文件后须重跑本节命令并更新指纹）。

## 3. 目检迭代记录（每次 read_image 后修正）

1. 初版：底部工具/知识组被窗口高度截断 → 改为按内容 bbox 自动裁边（`--window-size` 抬高 + Pillow crop）。
2. 第二版：中段约 80–150px 异常留白（`.basis` 与 `.main` 高度互相拉伸所致）→ 重构为「左侧流程列 + 右侧整列依据栏」，并把留白折算为行距。
3. 第三版：左侧「折叠布局 the fold」竖排字距过大 → 带宽标签改纯中文 `折叠布局`、`letter-spacing` 5px→3px。
4. 第四版（定稿）：补回缓存报告三块口径（GRAND LEDGER / FOLD ECONOMICS / LINE ITEMS）到「缓存账本」卡；tier 行文案压缩为单行。
5. 局部 3x 放大核查右侧栏、底部卡、菱形判定区：无杂点（此前疑似的杂点系预览 JPEG 降采样伪影；菱形上方「^」为菱形顶点本身）。
6. **第五次（源码级复核补丁）**：由只读子任务 `acp-extract` 对 `dist/index.js` + `dist/agent/*` 做常量级核对后修订——删去无出处的「原始历史 13.5M/4.8M/3.3M token」（论文 fig1 图注只给占比与每块跨度），补上「tier-2+3 占 8% 体量承载 37% 历史」「内核硬下限最后约 5 条 / 约 5K token」；⑦ 框内 9 个阶段名改为论文 §3.1 的**实名列表**；「缓存账本」卡补健康线 90% / 观察线 70% 与异常判据常量；`GC opt-in` 改为「GC 默认关闭」以消除断词换行。重渲染后尺寸 2764×2634，底部工具/知识带目检无截断、无断词孤字。

## 3b. 源码级交叉核对结论（子任务 `acp-extract`，2026-11-18）

| 结论 | 判定 |
| --- | --- |
| 9 阶段命名（assign-refs → … → render-refs） | ✅ 与论文 `模型驱动的分层增量压缩-免训练多代上下文管理.md` §3.1 完全一致；`dist/index.js` 另有 `stamp-timestamps` / `pre-transform-snapshot` / `view-latch` / `reconcile-live-ids` / `recommend` / `ccr-store` / `absorb-hide` 等工程节点 |
| tier 占比 92%/7%/<1%、跨度 ~11K/~55K/~204K、近期区 ~50K | ✅ 论文 fig1 附近一致 |
| 「13.5M/4.8M/3.3M token」 | ❌ **无证据**，已从图与 md 删除；4.8M 实为 §7 的「原始历史日增速率」，口径不同（已在 md 标注） |
| 近期区/保护区口径 | ✅ 修正为「内核硬下限最后约 5 条 / 约 5K token；生产原文区数十 K；首/末用户消息恒可见」（论文 §3.3） |
| `compress.nudgeGrowthTokens` 是否真实配置键 | ✅ **真实**（README.zh-CN.md:297、:301 明文；`dist/index.js` 的 `COMPRESS_SETTING_FIELDS` 含 `nudgeGrowthTokens`，共 27 处命中）。子任务称「键是 nudge.*、不存在 compress.nudgeGrowthTokens」**不成立**；实情是**两层并存**：用户面 `compress.nudgeGrowthTokens`，内核自适应 `resolveAdaptiveGrowth(limit, config.nudge)` 读 `nudge.growthFloor/growthRatio/growthCap/minGrowthFloor`。图中措辞两者都保留 |
| `pfa-` 前缀亲和 canonical id；`DERIVED_CHAIN_MAX_DEPTH = 8` | ✅ 确证；并新增辨析：`MAX_CHILD_CONVERSATION_DEPTH = 4` 属另一机制，勿混用 |
| dsh 宿主压缩门常量 | ✅ 确证（`dist/agent/dsh-compaction-gate.js`）；issue 号在 README 与代码注释间不一致，已在 md 内注明 |
| `hit<85%` / `miss≥5000` 与三分归因 | ✅ 确证（`ANOMALY_HIT_PCT=85`、`ANOMALY_MISS_TOK=5e3`、`TTL_SPIKE_TOK=1e4`、`HIT_HEALTHY_PCT=90`、`HIT_WATCH_PCT=70`） |
| 新增常量（应急阀 / tier 门槛 / CCR 默认值） | ✅ 已补入 md：`nudge.emergencyThresholdPct=0.95`、`truncate.threshold=0.95`、`terminalEscapeAfter=3`、`MAX_TRUNCATE_LATCH=64`、`tiers.tier2Trigger=1e3`、`tiers.tier3Trigger=2e3`、`promotionThreshold=5`、`ccr.enabled=false` |
| 子任务称 `src/session-id.ts`、`src/prefix-affinity.ts` 未在 dist 模块名清单中出现 | ⚠️ 未采纳为结论：这两个路径出自 **README.zh-CN.md**（:457、:473）的公开说明，属出口径；dist 打包后模块名不可见不能反证源文件不存在。图中沿用 README 口径 |

## 4. 内容准确性口径

- 术语与数值取自本机安装包，未依赖记忆：
  - 包根 `/Users/mima0000/.dsh/profiles/desktop/node_modules/billion-context`（版本 0.1.216）。
  - `$PKG/README.zh-CN.md`：`:48` 缓存健康 96–99%/≤2%、`:73` 模型决定而非硬截断 + acp-kernel、`:77` 分层摘要、`:291` 报告三块与 miss 拆解、`:297/:301` nudge 与 ~200k 算例、`:299` 出站重建 + 宿主压缩器关闭、`:418/:419/:426` 配置与 `persist.zstd`、`:435` 签名不变量、`:457/:473/:483` 会话识别 / 前缀亲和 / 派生血缘、`:471` DEAD 与 `#4805`、`:487/:491/:495` 存储与 GC。
  - `$PKG/paper/模型驱动的分层增量压缩-免训练多代上下文管理.md`（v0.2）：9 阶段流水线、多代可逆（LSM 树）、单次输出中位 185 token、70×、重获取 −63%、缓存读 94.2%、16% 未命中来自新增后缀、174,327 次调用/187.6 亿 token/204,800 零违规、286 亿/106 天仿真上界。
  - `$PKG/paper/figures/fig1-fold-layout.png` 及其图注：tier 常驻占比 92%/7%/<1%，单块中位跨度 ~11K→~55K→~204K（每层 ≈4–5×），tier-2+3 占 8% 体量承载 37% 历史内容——**图注未给每层原始 token 总量**。
  - 常量级口径（`$PKG/dist/index.js`，经 `acp-extract` 核对）：`ANOMALY_HIT_PCT=85`、`ANOMALY_MISS_TOK=5e3`、`HIT_HEALTHY_PCT=90`、`HIT_WATCH_PCT=70`、`nudge.growthFloor=5e4`、`nudge.growthRatio=0.05`、`nudge.minContextLimitPct=0.45`、`nudge.maxContextLimitPct=0.75`、`nudge.emergencyThresholdPct=0.95`、`tiers.tier2Trigger=1e3`、`tiers.tier3Trigger=2e3`、`promotionThreshold=5`、`DERIVED_CHAIN_MAX_DEPTH=8`、`MAX_CHILD_CONVERSATION_DEPTH=4`、`ccr.enabled=false`。

## 5. 未验证 / 遗留

- 图为**原理示意，非按比例时序图**（已在页脚声明）。
- 未逐行核对 `dist/` 的**分支逻辑**（如会话 id 提取、前缀亲和匹配的具体实现）；本图只引用 README 公开口径 + 论文阶段/数值 + 上表常量。`src/session-id.ts`、`src/prefix-affinity.ts` 属 README 出口径，dist 打包后无法验证源码路径本身。
- 代码注释与 README 的 issue 号存在不一致（dsh 压缩门：#1729 vs #1772/#2474/#3354），已在 md 内并列标注，不影响结论。
- PNG 体积约 1.33 MB（2764×2634）；若需更小体积可改 `--force-device-scale-factor=1.5` 或转 JPEG，代价是小字锐度。

## 6. 大白话版追加产物（diagram-plain）

- 触发：User said (m00322)「画个图，然后四个工具一定要带上，最好给点数据案例那种」；上游诉求见 (m00318)「太复杂了，先用大白话，告诉我大致的流程」。
- 结构：①六步流程（你发消息 → 认会话 → 拼好发出 → 攒够就折 → 老便签再折 → 按需还原）②四个工具卡（compress / decompress / search_context / acp_status，各带一句大白话 + 「什么时候用」）③「柜子（原文全留）vs 模型窗口（系统 + 便签堆 + 最近原文）」比喻 ④数据案例一（会话 90 万 → 13K、约 70×；折一次 2.6K → 185；门槛 每 +50K）⑤数据案例二（174,327 次调用、187.6 亿累计输入、平均 ≈10.8 万/次、缓存读 94.2%、204,800 窗口零违规）。
- 验收：外链=0（`grep -cE 'https?://|<img|@import'`）；PNG 2292×2261 @2x（CSS 1146×1131）；四个工具名各在源内命中 1 次以上；中文字形目检正常；六步行与底部工具/知识行分别裁切目检，无断词孤字、无截断。
- 指纹（sha256 前 16 位）：`diagram-plain.html=6aaa23df3fc53c22` · `diagram-plain.png=c910316226b45173`。
- 排版修正记录：a) 六步卡加 `min-height:84px` 使同行等高；b) ④ 卡内 `<b>` 造成顿号换行到行首 → 去粗体改纯文本；c) 清理一处无效 CSS 颜色占位。
- 口径：与主图同源（论文 v0.2 + `$PKG/README.zh-CN.md`）；案例数字均为论文/README 已发表值，未做二次推算；页脚已声明「大白话示意、非按比例」。
