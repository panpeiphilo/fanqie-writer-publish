# 故障排查

按症状索引。

## 1. `FileNotFoundError: [WinError 2]` 或 `agent-browser: command not found`

**原因**：Windows 下 npm 生成的 `agent-browser.cmd` 是批处理包装，`subprocess` 用 `CreateProcess` 无法直接执行它（macOS/Linux 的 shim 同理）。

**处理**：定位真正的平台二进制。`agent-browser.cmd` 内容会告诉你路径：

```bat
@ECHO OFF
"%~dp0node_modules\agent-browser\bin\agent-browser-win32-x64.exe" %*
```

脚本里的 `find_ab()` 已按 glob 自动找：

```
~/.workbuddy/binaries/node/versions/*/node_modules/agent-browser/bin/agent-browser-<platform>
/usr/local/lib/node_modules/agent-browser/bin/agent-browser-linux-x64
```

找不到就 `npm root -g` 查一下实际位置，把路径加进 `find_ab()` 的候选列表。

## 2. `agent-browser --version` 正常但一跑就崩

**原因**：PATH 上的 `node` 是坏的（SIGILL / exit 133）。agent-browser 内部会 spawn 一个 Node 子进程。

**验证**：

```bash
node -e "console.log('ok')"
```

不输出 `ok` 就是 Node 的问题。换一个可用 Node，或在命令前临时前置 PATH。

## 3. 扫码登录二维码扫不出来

按顺序排查：

| 现象 | 原因 | 处理 |
|---|---|---|
| 截图里的码很小、糊 | 整页截图，二维码只占 148px | 从页面直接取原图：`img[src^="data:image/png;base64"]`，原图 512×512 |
| 取出来还是扫不了 | 超过 2 分钟有效期 | 重新加载页面刷新二维码，立刻扫 |
| 放大到 5 倍仍然不行 | 远程桌面（RDP）画面压缩，细密模块糊了 | 改走「验证码登录」：输手机号 → 点获取验证码 → 人工报 6 位码 |
| 提示「二维码已失效」 | 页面停留太久 | 同第 2 条 |

取原图的命令：

```bash
agent-browser eval "document.querySelector('img[src^=\"data:image/png;base64\"]').src"
```

## 4. 「章节管理页未就绪（掉登录）」

- 先确认没有被踢下线：`agent-browser eval "location.href"`，如果跳到 `/main/writer/login` 就是掉登录了。
- `agent-browser close --all` 之后 profile 可能换新，需要重登。
- 也可能是页面还没渲染完：把 `wait_bool` 的 timeout 从 40 调到 60 再试。

## 5. 「草稿箱 tab 未出现新建草稿」

必须**先点草稿箱 tab**。停在「章节管理」tab 时，页面上只有「新建章节」。检查 tab 选择的 JS 是否真的点到了（`[role="tab"]` 的 innerText 是否包含「草稿箱」）。

## 6. 「编辑页 ProseMirror 未渲染」

SPA 从路由跳转后编辑器挂载有延迟，实测 2-5 秒。脚本已等 30 秒；仍失败说明页面白屏或接口 500，重新 `open` 一次。

## 7. 保存了但正文是空的

**几乎一定是用了 `innerHTML` 注入**。ProseMirror 不认 DOM 直接改写，必须走 `execCommand('insertText')` 或模拟键盘输入。用 `el.querySelectorAll('p').length` 自检能立刻发现。

## 8. 「段落数不符」

| 可能原因 | 检查 |
|---|---|
| 源 txt 里有全角空格（`　`）或零宽字符 | 清洗后再注入 |
| 段落中有空段 | 解析时已过滤空行，若 PM 仍多出段落，说明某个字符触发 splitBlock |
| 编辑器里残留旧内容 | 注入前必须 `selectAll` + `delete` |

排除法：先只注入前 5 段，看 `p` 数，再全量。

## 9. 「字数偏差过大」

- 差 1-3 字：正常，平台标点口径不同。
- 差几十字：可能有段落被吞（检查开头和结尾），或源文件本身截断。
- 平台显示 `-`：刚提交/审核中的章节列表可能不显示字数，去 `preview` 页面看实际内容。

## 10. 版本冲突弹窗反复出现

**原因**：同一个草稿在多端同时打开。自动化跑之前把内置浏览器里同作品的编辑页关掉。

脚本处理是点「继续编辑本地」，但更根本的办法是避免并发编辑。

## 11. 章号重复了怎么办

后台不会拦截重复章号。发现重复后：

1. 在章节管理页找到重复的那一章
2. 删除（部分状态下删除需要走审核/客服）
3. 用 `--force` 重传前，先确认 `read_existing_nums` 是否正常工作

预防：默认开启「后台已有章号跳过」，不要随手加 `--force`。

## 12. 抓不到章节行

列表可能是虚拟滚动，或表结构改版。用 `agent-browser snapshot` 看真实结构，然后改 `check_status.py` 里的 `GRAB` 选择器。class 名不可靠（编译生成），优先依赖 `table tr` + `td` 顺序。

---

## 8. `agent-browser open` 恒报 `Chrome exited early (exit code 0)`

**症状**：`doctor` 的 launch test 直接 fail；`eval` / `connect` 有时不是失败而是被
**SIGTERM 打断**（进程直接没输出就死）。

**原因**：agent-browser 内部自起 Chrome 的通道在部分 Windows/RDP 环境不可用，
与 Node、与 Chrome 版本都无关，换 profile 也没用。

**处理**：**弃用 agent-browser，改纯 CDP 通道**：

```bash
python scripts/fanqie_upload_cdp.py --book-id <bookId> --from 148 --to 149 --dir ./chapters
python scripts/fanqie_volume.py --book-id <bookId> --list
```

`scripts/cdp_client.py` 自带零依赖 CDP 客户端（手写 WebSocket），
用 `--headless=new` 起 Chrome + 持久 profile，可以复用已登录的 cookie。

## 9. 建卷报 `-4054 暂不支持创建多个无章节的分卷`

**不是脚本 bug，是平台规则**：后台不允许同时存在两个空卷。

**处理**：先给已建好的空卷挂上至少一章（上传一章到该卷），再建下一卷；
或者干脆按发布节奏走——上一卷快要启用时再建下一卷。

## 10. 草稿存成「第 章 XXX」（章号丢失）

**原因**：用「点击 + Ctrl+A + insertText」填章号框，headless 下焦点丢失，
只有标题填进去了。

**处理**：
1. 改用原生 setter（见 `backend-dom.md` §7）；
2. 写完必须回读 `input.value` 比对；
3. 已经存坏的，用编辑页 URL 打开该草稿补章号：行内 `<a href>` 里带 `chapterId`，
   拼 `/publish/{chapterId}?enter_from=newdraft` 即可直达，不用点列表。

## 11. 正文只进去 2 段 / 存成空章

**原因**：`document.execCommand('insertText')` 需要编辑器**真实焦点**，
直接 `el.focus()` 在 headless 下不够。

**处理**：先用 `Input.dispatchMouseEvent` 在编辑器区域内点一下，再 `focus()` +
`selectAll` + `delete` + `insertText`，然后按 `<p>` 数量与净字数双校验，
不符重试（最多 3 次）。`fanqie_upload_cdp.py` 的 `inject_body()` 已内置。

## 12. `Page.close` 之后所有命令 30s 超时

**原因**：关掉的正是自己连着的那个标签页，WebSocket 随之失效。

**处理**：**不要对主标签页调 `Page.close`**。要换页面就 `Page.navigate` 到新 URL。

## 13. `TimeoutError: timed out`（`Page.navigate` 无响应）

**原因**：socket 超时太短（默认 30s），章节管理页首次加载会超过。

**处理**：`cdp_client.WS(timeout=120)`、`CDP.call` 循环 180s（已在脚本里设好）。
另外 Chrome 起不来时 `launch()` 会自动重试 3 次——「启动即退出 exit=0」是偶发的。

## 14. 幂等判定要看卷，不能只看章号

只按章号跳过的话，「章号对但卷错」的章节会被静默放过、永远修不好。

**处理**：跳过条件写 `章号已存在`；若还需校验归属，用
`fanqie_volume.py --assign 148="第三卷：中层管理"` 显式改，别指望自动修。

## 15. `--list` 卷列表是空的 / 一开跑就跳登录页

**症状**：脚本能起 Chrome，也不报错，但「服务端卷列表」一条都没有；
或者 `location.href` 里带 `/login`。

**原因**：Chrome 用的 profile 不是你登录过的那个。登录态（Cookies）是按
`--user-data-dir` 隔离的，换了目录就等于换了个没登录的浏览器。
典型场景：默认在 `~/.fanqie-profile`，而你当初是在书稿目录旁边
（比如 `~/.fanqie-profile`）扫的码。

**排查**（一条命令看清最终用的是哪个目录、从哪来的）：

```bash
python scripts/fanqie_config.py
```

```
profile   : ~/.fanqie-profile        [config.json]
✅ profile 可用：~/.fanqie-profile
```

- 来源列显示 `[config.json]` / `[环境变量 FANQIE_PROFILE]` / `[自动发现（含登录态）]` / `[默认]`
- 打 ❌ 说明目录都不存在；打 ⚠️ 说明目录在但没有 Cookies（没登录过或登录态已过期）

**处理**（三选一，优先级从高到低）：

```bash
# 1) 写进配置文件（一劳永逸）
cp config.example.json config.json
#    改 config.json 里的 "profile" 为真正有登录态的那个目录

# 2) 环境变量（临时）
FANQIE_PROFILE="~/.fanqie-profile" python scripts/fanqie_volume.py --list

# 3) 重新登录到这个 profile
python scripts/fanqie_upload_cdp.py --from 1 --to 1 --dir ./ch --headed
```

**自动发现**：没有配置、且默认目录为空时，脚本会依次在
`<当前目录>/.fanqie-profile`、`<上级目录>/.fanqie-profile`、`~/.fanqie-profile`、
`<skill根>/.fanqie-profile` 里找一个带 Cookies 的用，并在自检里标成
`[自动发现（含登录态）]`。所以「登录态在书稿目录旁边」这种情况通常直接能跑，
但**换个目录执行就可能失效**——长期用还是显式写进 `config.json` 稳妥。

> 判断「有没有登录态」的口径：profile 目录下存在
> `Default/Network/Cookies`（新版 Chrome）或 `Default/Cookies`（旧版）。

---

# 2026-12 新增：实战里真正卡住的几类

## 16. 草稿存成「未命名草稿」，但 DOM 回读是对的（假通过）

**症状**：脚本打印的表单值 `num='150' title='造谣'` 完全正确，存出来却是「未命名草稿」。

**原因**：React 17+ 的 `_valueTracker` 缓存了旧值。只做「原生 setter + input 事件」时，
tracker 认为值没变，**直接跳过 onChange**，React state 里始终是空。
DOM 的 `e.value` 被你改成功了，所以回读校验会骗你说没问题。

**处理**（`fanqie_upload_cdp.py:set_input()` 已修）：

```js
const tr = e._valueTracker; if (tr) tr.setValue('');   // 必须
e.focus();
s.call(e, value);
e.dispatchEvent(new Event('input',  {bubbles:true}));
e.dispatchEvent(new Event('change', {bubbles:true}));
e.dispatchEvent(new Event('blur',   {bubbles:true}));  // 部分组件不派发 blur 不提交
```

**已经存坏的**：新建页改不动，但**已有的草稿编辑页改得动**（差异在页面类型）：

```bash
python scripts/verify_draft.py --book-id <bookId> --num 150 --fix-title "造谣"
```

## 17. 草稿箱「字数」列和本地对不上 / 存完回读「未见本章」

两个独立问题，常一起出现：

1. **字数列不可信**：实测 148-151 比本地净字多 256/592/343/253，而 143-147 完全相等；
   也有提交后长时间不刷新的。**不能拿它判断正文好坏。**
2. **只读了第 1 页**：草稿箱每页 15 条，超过 15 篇后新章在第 2 页，
   `draft_list()` 只扫当前页就会判「不存在」→ 重复上传，或存完回读误报失败。

**处理**：用 `verify_draft.py` 进编辑页比 段/净字/首末段；`draft_list()` / `chapter_states()`
已改为翻完所有页。

## 18. 待发布（已排定时）章：没有「存草稿」按钮

**症状**：`_rebody` / `_fix_draft` 类脚本停在「找不到存草稿」或「p=2 段数不足」，
页面顶部却显示「已保存」「正文字数 0」。

**原因**：`publish/{cid}` 编辑页对「待发布」章**不渲染「存草稿」**，只有「下一步」。
这不是脚本写坏了，平台就是不让改已排期的正文。

**处理**：① 后台人工改；② 先取消定时 → 回落草稿态 → 重灌 → 重新设定时。
`fanqie_upload_cdp.py` 已加状态预检，会直接跳过并打印原因。

## 19. 版本冲突弹层吃掉焦点 → 正文只进 2 段

**症状**：inject 打印 `p=2 字=28`，重试三次都一样。

**原因**：编辑页有「继续编辑 / 放弃」的版本冲突弹层，焦点在弹层上。

**处理**：先 `click_text('继续编辑')` 再 inject。`verify_draft.open_editor()` 已内置。
若该章已排期，即使灌进去也存不下（见 18），别浪费时间重试。

## 20. Chrome 启动即退出 `exit=21`

**不是 profile 被锁**：先确认没有残留进程与锁文件。

```bash
netstat -ano | grep :9222
ls .fanqie-profile/Singleton*      # 不该有
```

排除后**等 8-10 秒原样重跑**即可成功。`launch()` 已内置 3 次重试，仍失败就属于这一类。

## 21. Chrome 起不来，但 `--dry-run` 一切正常

`--dry-run` 在启动浏览器**之前**就返回了（只解析文件），所以它绿不代表能连后台。
真跑失败时先看是不是登录态 / 端口 / 进程问题，别怀疑解析。

## 22. 改了本地稿，后台草稿还是旧的

草稿箱是**独立副本**，改本地 txt 不会同步。必须重新灌一次：

```bash
python scripts/fanqie_upload_cdp.py --book-id X --from N --to N --dir "03-发布版" --force
python scripts/verify_draft.py --book-id X --num N --dir "03-发布版"
```

`--force` 会**新建一篇同章号草稿**（不是覆盖原草稿），跑完要回草稿箱删掉旧的那篇。
改动未发布章节更稳的做法是走编辑页重灌：

```bash
python scripts/verify_draft.py --book-id X --num N --dir "03-发布版" --rebody
python scripts/verify_draft.py --book-id X --num N --dir "03-发布版"
```

`--rebody` 只在**草稿态**可用；待发布章会被平台拦住（见第 18 条）。
批量重灌建议一次一个进程处理多章（`--range`），别逐章反复起 Chrome。

## 23. 用 `?enter_from=newdraft` 打开已有草稿 → 平台多出一篇新草稿

**症状**：只想读/改第 N 章的草稿，结果草稿箱里多了一篇别章的稿子（内容还完整）。

**原因**：`newdraft` 是「**新建草稿**」入口，不是编辑入口。它会新建一篇草稿，
并把 profile 里自动保存（IndexedDB/localStorage）的旧内容恢复出来。
2026-12 实测：用它打开第 197 章的 cid，多出「第198章 名单」草稿（3003 字，与本地一致）。

**处理**：编辑已有草稿只用行内自带链接
`/main/writer/{bookId}/publish/{cid}/?enter_from=modifydraft`。
`verify_draft.py` 已改为优先取行内 href；`EDIT` 常量也改成 `modifydraft` 兜底。

**已经多出来的草稿**：先在后台核对内容，确认是副本再删；不要脚本盲删。

## 24. 验稿读到「段数少一半 / 首段对不上 / 章号框为空」

**症状**：刚打开编辑页就比，平台段数只有本地一半，首段完全不是本地那句，章号/标题是空。
再等十几秒重读又全对。

**原因**：SPA 过渡态。打开编辑页会先渲染上一篇的 DOM 或自动保存稿，
`ProseMirror` 一出现就求值，读到的是半成品。固定 sleep 不可靠。

**处理**：等「**首段与本地一致 + 字符数连续两次相同**」再读。
`verify_draft.wait_for_chapter()` 已实现，超时会明确提示
「编辑页没有渲染出本地第 N 章的首段」。

## 25. `check_status` 只看到 2 章 / 分页点不到

**症状**：明明有 197 章，只统计到 2 条；或页码在 DOM 里但点了没反应。

**原因**：
1. **章节管理页始终带卷筛选**，默认停在「第四卷：合伙人」，就只显示该卷的 2 章；
   下拉里**没有「全部」选项**，只能逐卷切。
2. 分页器在首屏之外（y≈1340，窗口高 1000），`Input.dispatchMouseEvent` 按坐标点击会落空。

**处理**：遍历所有卷（`.byte-select-option` 逐项切换），点页码前先
`scrollIntoView({block:'center'})`。`chapter_states()` / `table_pages()` 已实现。

## 26. 想删掉多余草稿，但找不到删除按钮

**症状**：草稿箱表头有「操作」列，肉眼看不到可点的删除入口。

**原因**：删除是**无文字图标**，藏在操作列里：
`<span class="icon-delete tomato-delete"></span>`，同一格里还有编辑图标
（`<a class="link" href="...?enter_from=modifydraft">` 包着 `icon-edit`）。
`innerText` 读出来是空串，所以按文字找按钮永远找不到。

**处理**：按坐标点 `.icon-delete`。确认弹窗是 `.global-confirm-modal`，
标题「确定删除该草稿内容？」，正文「删除后该草稿不可恢复」，按钮「取消 / 删除」
（危险按钮 `arco-btn-primary`，文本就是「删除」）。

**已经封装**：`delete_draft.py`（默认 dry-run，须 `--yes`）。

```bash
python scripts/delete_draft.py --num 198,199 --dry-run
python scripts/delete_draft.py --num 198,199 --yes
```

**注意**：删完该章号在后台就空了（既无草稿也无发布记录），要按正常流程重新上传。
2026-12-03 实测：删 3 篇（198/199/未命名），草稿箱 20 → 17，逐篇回读确认，无其他章受影响。
