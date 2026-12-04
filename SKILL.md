---
name: fanqie-writer-publish
description: 把本地章节 txt 批量搬运到番茄小说作家后台的草稿箱，并可新建/切换分卷（ProseMirror 正文注入、受控 input 填章号、幂等跳过、断点续传）。当用户需要把小说章节上传/导入/搬运到番茄作家后台、批量建草稿、新建分卷或把章节归到指定卷、核对后台章节状态，或问「怎么把稿子批量放到番茄后台」「上传到草稿箱」「帮我建卷」时使用。仅写草稿，不点发布。
agent_created: true
---

# 番茄作家后台批量上传与分卷

## 适用场景

- 手上有成百章本地稿（单章 txt 目录，或一个合并的发布版 txt），要搬进番茄作家后台
- 网文作者日更排期，需要把未来几天/几周的章节提前放进草稿箱
- 长篇要分卷，后台卷还没建齐，或章节归错了卷
- 后台章节状态对不上账，要核对「哪些已发布、哪些排了定时、哪些还在草稿箱」

不适用：改正文内容、调排版、发布、定时发布设置。这些交给人工在后台做。
其中「**改已发布章节**」虽然技术上可自动化（`?enter_from=modifychapter` 五段式），
但最后一步必须点「确认发布」，越过本技能的安全线，所以只提供流程文档
（`references/modify-published.md`），不提供脚本。

## 前置条件

1. **本机有 Chrome**（路径找不到时用环境变量 `CHROME_PATH` 指过去，或写进 `config.json`）
2. **已登录 fanqienovel.com**，且登录态落在持久 profile 里
   - 默认 profile：`~/.fanqie-profile`（改法见下节「配置」）
   - 首次使用：`python scripts/fanqie_upload_cdp.py ... --headed` 打开有头浏览器，人工扫码一次
3. **知道 bookId**：章节管理页 URL 里那串数字
   `https://fanqienovel.com/main/writer/chapter-manage/<bookId>`
4. **章节文件格式**：首行为 `第N章 标题`，其后每行一个自然段，空行会被忽略；
   文件名支持 `第148章_标题.txt` 与 `第148章-标题.txt` 两种分隔符

## 配置（profile / bookId 不用每次敲）

```bash
cp config.example.json config.json     # 只需改 profile 和 book_id 两项
python scripts/fanqie_config.py        # 自检：打印生效值 + 来源 + profile 能否用
```

`config.json` 已在 `.gitignore` 里，不会被提交。**不要**把真实路径写进
`config.example.json`（那是模板）。

| 键 | 环境变量 | 默认 | 说明 |
|---|---|---|---|
| `profile` | `FANQIE_PROFILE` | `~/.fanqie-profile` | ★ Chrome 持久化目录，登录态在这 |
| `book_id` | `FANQIE_BOOK_ID` | 空 | 配了就能省掉 `--book-id` |
| `chrome` | `CHROME_PATH` | 自动探测 | 只在探测不到时需要 |
| `cdp_port` | `FANQIE_CDP_PORT` | `9333` | 端口被占用时改 |
| `volume` | `FANQIE_VOLUME` | 空 | 批量上传的默认目标卷 |
| `interval` | `FANQIE_INTERVAL` | `45` | 每章间隔秒数 |

取值优先级：**命令行参数 > 环境变量 > config.json > 自动发现 > 内置默认**。

**profile 自动发现**：如果配置里没给（或默认的 `~/.fanqie-profile` 是空的），
脚本会依次去 `<当前目录>/.fanqie-profile`、`<上级目录>/.fanqie-profile`、
`~/` 找带 Cookies 的目录并自动采用。所以「登录态放在书稿目录旁边」这种情况
不配也能跑，但**建议还是显式写进 config.json**，免得换目录跑就失效。

配置文件查找顺序：`$FANQIE_CONFIG` → `./config.json` → `<skill根>/config.json` →
`~/.fanqie/config.json`。

> **通道说明**：优先用**纯 CDP**（`*_cdp.py` 系列，零依赖，本机实测可用）。
> 老的 `fanqie_upload.py` 依赖 agent-browser，在部分 Windows/RDP 环境中会
> `Chrome exited early (exit=0)` 或进程被 SIGTERM，属于环境问题，不是脚本 bug。
> 见 `references/troubleshooting.md` §8。

## 工作流

### 步骤 0：分卷盘点（要分卷就先做这步）

```bash
python scripts/fanqie_volume.py --book-id <bookId> --list
```

读的是**章节管理页的卷筛选下拉**（服务端数据）。别用编辑页弹窗里的列表判断——
本地未提交的新建项和已落库的卷长得一模一样。

建卷：

```bash
python scripts/fanqie_volume.py --book-id <bookId> --create 合伙人
```

只给卷名，**不要带「第N卷：」前缀**（后台自动编号，前缀是只读的）。
建完会再读一次服务端列表确认。

> **平台硬限制**：不允许两个空卷并存。新建一卷后立刻再建下一卷会返回
> `-4054 暂不支持创建多个无章节的分卷`。要么先给上一个空卷挂一章，要么按发布节奏
> 到点再建。详见 `references/backend-dom.md` §8.5。

### 步骤 1：先体检，确认后台停在哪一章

```bash
python scripts/check_status.py --book-id <bookId> --last 15
```

输出各章的字数、状态（已发布/待发布/草稿）、定时时间。**先看清楚再上传**——
如果列表里有 `待发布` + 未来时间，那是已排定的定时发布，不是「没发出去」，
而且**它不在草稿箱里**，只按草稿箱判「缺章」会重复建稿。

`check_status.py` 已改为纯 CDP。注意两个坑：**章节管理页始终带卷筛选**（默认只看当前卷），
**草稿箱每页 15 条**。脚本会遍历所有卷、翻完所有页再统计。

### 步骤 2：干跑，只看解析结果

```bash
python scripts/fanqie_upload_cdp.py --book-id <bookId> --from 148 --to 152 \
    --dir ./chapters --dry-run
```

确认章号、标题、段落数、字数都对得上，再真跑。

### 步骤 3：真跑，小批量验证

```bash
python scripts/fanqie_upload_cdp.py --book-id <bookId> --from 148 --to 149 \
    --dir "03-发布版" --volume "第三卷：中层管理" --interval 45
```

`--volume` 建议显式给。编辑页的默认卷继承自「章节管理页当前选中的卷」，
不写就可能全落进同一卷里。

脚本会自动跳过三类章：**草稿箱已有**、**已发布**、**待发布**（后两类不在草稿箱，
必须靠状态预检识别）。

### 步骤 4：逐章验稿（别信列表的字数）

```bash
python scripts/verify_draft.py --book-id <bookId> --range 148-149 --dir "03-发布版"
```

进编辑页实读，比对 **段数 / 净字 / 首末段**，全过才退出码 0。
草稿箱列表那列「字数」不可信（平台口径差异 + 延迟刷新），只看它等于没验。

### 步骤 5：确认无误后放量

```bash
python scripts/fanqie_upload_cdp.py --book-id <bookId> --from 150 --to 165 \
    --dir ./chapters --volume "第三卷：中层管理" --interval 60
```

每次不超过 15 章，中间停一次。脚本会读草稿箱已有章号自动跳过（`--force` 可强制重传）。

### 步骤 6：归属修正（只在确认卷错了时用）

```bash
python scripts/fanqie_volume.py --book-id <bookId> --assign 148="第三卷：中层管理"
```

会打开该草稿 → 选卷 → 点「确定」→ 存草稿 → 回读页头卷名。

## 四条硬约束

1. **只点「存草稿」，永不点「下一步」**。「下一步」会进入发布流程（立即/定时发布），
   发布不可撤销，且直接影响全勤、星火等奖项的时间点判定。发布权留给作者。
2. **幂等优先**。上传前 **同时读草稿箱（翻完所有页）+ 章节管理页状态**：草稿箱已有同章号跳过；
   已发布/待发布也跳过（它们不在草稿箱，只看草稿箱会重复建稿）。后台不阻止重复章号，
   重传会造成读者看到两章同号，删除还要走审核。除非确认过，不要加 `--force`。
3. **节流按墙钟算**。平台上测的是「短期内高频创建章节」，看的是**每章实际耗时**，
   不是 `--interval` 参数。单章灌正文 + 切卷 + 存草稿本身约 40-60 秒，所以
   `--interval 15` 的实际节奏也有 ~58 秒/章；但**别把 interval 当成唯一闸门**：
   单次 ≤15 章、单章正文 3000-4500 字、批量时 interval 给 45-60 更稳。
4. **一次进程干完**。Chrome 随脚本退出而结束，**不能跨脚本调用保持浏览器会话**。
   批量上传要在同一条命令里跑完，别指望「先开浏览器，再另开一个脚本连上去」。

## 关键技术点

### 正文：ProseMirror

- 直接改 `innerHTML` → React 内部状态不更新，保存后是空章
- 改 `value` → contenteditable 没有 value，无效
- 正确做法 → 先真实点一下编辑器，再 `document.execCommand('insertText', false, paras.join('\n'))`，
  PM 会把每个 `\n` 转成独立 `<p>`
- **平台 p 数 = 本地段数 + 1**（末尾占位空段），不占字数，不要去删
- 校验用「p ≥ 段数-1」且「净字数差 ≤30」，别用严格相等

### 章号 / 标题：受控 input（**必须清 React 值缓存**）

用「点击 + Ctrl+A + insertText」会丢焦点，章号填不进去 → 存成「第 章 XXX」。

只做原生 setter + `input` 事件**也不够**：React 17+ 用 `_valueTracker` 缓存上一次的值，
tracker 认为值没变就**直接跳过 onChange**，state 里始终是空 → 存出来是「**未命名草稿**」，
而 DOM 的 `e.value` 回读却是对的（**假通过**，最容易骗过人）。

正确写法是四件套，缺一不可：

```js
const s = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
const tr = e._valueTracker;
if (tr) tr.setValue('');                  // ① 清缓存，让 React 认为这是一次真实变更
e.focus();                                // ②
s.call(e, '148');                         // ③ 原生 setter
e.dispatchEvent(new Event('input',  {bubbles: true}));
e.dispatchEvent(new Event('change', {bubbles: true}));
e.dispatchEvent(new Event('blur',   {bubbles: true}));   // ④ 不派发 blur，部分组件不提交
```

`--dry-run` 看不出这个问题，**只能看存完之后的草稿箱名字**：出现「未命名草稿」＝没进 state。

补救：新建页改不动时，**打开已有草稿的编辑页能改**（差异在页面类型，不在写法）：

```bash
python scripts/verify_draft.py --book-id <bookId> --num 150 --fix-title "造谣"
```

### 字数口径：三个数不是一回事

| 数 | 来源 | 用途 |
|---|---|---|
| 本地 txt 总字符 | 含首行「第N章 标题」 | 不能直接和后台比 |
| 本地正文净字 | 剥掉标题行后去空白 | ★ 与后台正文比的基准 |
| 后台正文净字 | 编辑页 `.ProseMirror` innerText 去空白 | 验稿基准 |
| 草稿箱列表「字数」 | 平台统计 | **不可信**：实测有比本地多 200-600 字的，也有滞后不刷新的 |

所以：验正文一律用 `verify_draft.py` 进编辑页读，别拿列表字数列、也别手算 txt 大小。

### 草稿箱分页：只读第一页会漏章

草稿箱与章节管理页各有一个分页器，**每页 15 条**。草稿超过 15 篇后，
第 2 页的章号在第一页读不到 → 会被判成「后台没有」→ **重复上传**，
或者存完回读报「未出现」的假失败。`draft_list()` / `chapter_states()`
已改为翻完所有页；自己写临时脚本时务必照做。

### 清理误建 / 重复草稿

草稿箱只能删，不能覆盖。误建（例如走错 `newdraft` 入口）、重复上传产生的多余稿，
用 `delete_draft.py` 清，**默认只打印不删**：

```bash
# 1) 先看会删哪些
python scripts/delete_draft.py --book-id <bookId> --num 198,199 --dry-run
python scripts/delete_draft.py --book-id <bookId> --name "第章" --dry-run   # 未命名草稿

# 2) 确认无误后真删（不可逆）
python scripts/delete_draft.py --book-id <bookId> --num 198,199 --yes
```

删除前必须让用户明确点头，并核对「名称 + 字数」与本地稿一致——**别脚本盲删**。
脚本只碰草稿箱，不会动已发布 / 待发布章；每删一篇会重新载入回读验证。
删完记得提醒用户：这些章号在后台就空了，要按正常流程重新上传。

### 进编辑页：只认行内的 `?enter_from=modifydraft`

草稿箱每行自带编辑链接：

```
/main/writer/{bookId}/publish/{chapterId}/?enter_from=modifydraft
```

**不要自己拼 `?enter_from=newdraft`** —— 那是「新建草稿」入口，不是编辑。
实测（2026-12）用它打开第 197 章的 cid，平台凭空多出一篇「第198章 名单」草稿
（还把 profile 里自动保存的旧内容带了出来）。要改草稿就直接用行内的 href。

更稳的做法是**点行内那个编辑链接**（`<a href="...modifydraft">`），而不是 `Page.navigate`——
SPA 有时会吞掉程序化跳转，点链接等价于人工操作，`verify_draft.open_editor()` 已这么做。

### 读编辑页：必须等目标章真的渲染出来

SPA 打开编辑页时会**先短暂显示上一篇的 DOM / 自动保存稿**，固定 sleep 后读到的是过渡态：
段数少一半、首段对不上、章号框为空——看着像「传坏了」，其实只是没加载完。

判据：**首段与本地一致 + 字符数连续两次相同**，再去比段数/净字/首末段。
`verify_draft.wait_for_chapter()` 已实现；自己写脚本务必照做。

### 待发布（已排定时）章：草稿通道改不了

`publish/{cid}` 编辑页对「待发布」章节**不渲染「存草稿」按钮**，只有「下一步」。
此时脚本会停在「找不到存草稿」或「p=2 段数不足」，但**不会破坏线上正文**。
想改只有两条路：① 后台人工改；② 先取消定时 → 回落草稿态 → 重灌 → 重新设定时。

### React 元素点击

`element.click()` 对番茄后台无效，要用 `Input.dispatchMouseEvent` 派发真实
mousedown/mouseup。`cdp_client.py` 的 `click_at()` 已封装。

详细 DOM、选择器、分卷弹窗结构、版本冲突弹窗处理见 `references/backend-dom.md`。

平台规则、发文额度、全勤字数线、节流参数依据见 `references/risk-control.md`。

掉登录、扫码扫不出、编辑器未渲染、段落数不符、建卷 -4054、Chrome 起不来等故障见
`references/troubleshooting.md`。

## 脚本

| 脚本 | 作用 |
|---|---|
| `scripts/fanqie_config.py` | 配置读取（profile / bookId / chrome / 端口），`python scripts/fanqie_config.py` 即自检 |
| `scripts/cdp_client.py` | 零依赖 CDP 客户端：起 Chrome、连标签页、执行 JS、派发真实鼠标/键盘事件 |
| `scripts/fanqie_upload_cdp.py` | **主推**：解析章节 → 读草稿箱（含所有页）+ 状态预检 → 逐章新建草稿 → 填章号/标题/正文 → 切卷 → 存 → 回读校验 |
| `scripts/verify_draft.py` | **验稿**：进编辑页实读，比对段数/净字/首末段；`--fix-title` 补「未命名草稿」 |
| `scripts/fanqie_volume.py` | 分卷：`--list` 读服务端卷列表 / `--create` 建卷 / `--assign` 改章归属 |
| `scripts/check_status.py` | 抓后台章节状态（纯 CDP，翻完所有页），可导出 CSV；`--dir` 比对仅作参考 |
| `scripts/delete_draft.py` | **删草稿**（不可逆）：`--num 198,199` / `--name "第章"`，默认只打印，须加 `--yes` 才真删 |
| `scripts/fanqie_upload.py` | 旧版（依赖 agent-browser），**多数机器上不可用**，仅留作备用 |

`fanqie_upload_cdp.py` 主要参数：

| 参数 | 说明 |
|---|---|
| `--book-id` | 作品 ID；config.json 里配了 `book_id` 可省 |
| `--from` / `--to` | 章节范围（闭区间） |
| `--dir` | 单章 txt 目录（`第148章_标题.txt` 或 `第148章-标题.txt`） |
| `--file` | 合并 txt，按 `第N章 标题` 自动切章 |
| `--volume` | 目标分卷全名，如 `"第三卷：中层管理"`（默认取 config 的 `volume`） |
| `--interval` | 每章之间的休眠秒数，默认 45（取 config 的 `interval`）；实际节流看墙钟 |
| `--dry-run` | 只解析不写入（不启浏览器，也验不出章号填不填得进） |
| `--force` | 跳过「后台已存在」检查；**会新建同章号草稿，不是覆盖**（慎用） |
| `--headed` | 开有头浏览器（首次登录用） |

## 交付时的表达方式

上传完成后主动给用户这张表，而不是只说「传完了」：

| 章 | 标题 | 平台净字 | 卷 | 状态 | 验稿（段/字/首末段） |
|---|---|---|---|---|---|

验稿列来自 `verify_draft.py`，写「✔ +0/+0」或具体差异。**没跑验稿就不要填「正常」**。
并明确说明：**草稿箱里的章节还没有发布时间，需要你在后台逐篇点「下一步」设时间**。
顺带提醒下一个可用的发布日，避免和已有的定时撞车。
