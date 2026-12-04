#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fanqie_upload_cdp.py — 纯 CDP 通道：把本地章节灌进番茄作家后台草稿箱

和 fanqie_upload.py 的区别：不依赖 agent-browser（那套在本机会起不来），
自己起 Chrome、自己说 CDP，所以在任何装了 Chrome 的机器上都能跑。

用法
  # 单章 txt 目录
  python scripts/fanqie_upload_cdp.py --book-id <bookId> \
      --from 148 --to 149 --dir "D:/book/03-发布版" --volume "第三卷：中层管理"

  # 合并成一个 txt 的发布版
  python scripts/fanqie_upload_cdp.py --book-id <bookId> \
      --from 148 --to 149 --file "./《书名》发布版.txt"

  # 只看解析，不写后台
  python scripts/fanqie_upload_cdp.py --book-id X --from 148 --to 149 --dir ./ch --dry-run

设计
  - 只点「存草稿」，永不点「下一步」
  - 幂等：先读草稿箱已有章号，已存在的跳过
  - 每章存完回读草稿箱确认，未见本章即停（不静默跳过）
  - 动作全部在同一个进程内完成：Chrome 随脚本退出而结束，不能跨调用保持会话
"""
import argparse
import glob
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cdp_client as C  # noqa: E402
import fanqie_config as CFG  # noqa: E402

MANAGE = 'https://fanqienovel.com/main/writer/chapter-manage/%s'
HEAD_RE = re.compile(r'^第\s*(\d{1,4})\s*章[\s　:：.、]*(.*)$')
WORD_TOLERANCE = 30
DRAFT_HEADER = '修改时间'      # 草稿箱表：名称｜字数｜修改时间｜操作
MANAGE_HEADER = '状态'         # 章节管理表：名称｜字数｜状态｜时间｜操作
STATUS_KW = ('已发布', '待发布', '审核中', '审核不通过', '已下架', '草稿')

# 章号框：class 含 serial-input 且宽度 < 160（标题框约 508）
NUM_EXPR = ("[...document.querySelectorAll('input.serial-input')]"
            ".filter(i=>{const w=i.getBoundingClientRect().width;return w>20&&w<160;})[0]")
TITLE_EXPR = "document.querySelector('input[placeholder=\"请输入标题\"]')"


# ---------------------------------------------------------------- 章节解析

def parse_file(path, lo, hi):
    """合并版 txt：按「第N章 标题」切章"""
    raw = open(path, encoding='utf-8').read().replace('\r\n', '\n')
    out, cur = [], None
    for line in raw.split('\n'):
        m = HEAD_RE.match(line.strip())
        if m:
            if cur:
                out.append(cur)
            cur = {'num': int(m.group(1)), 'title': m.group(2).strip(), 'paras': []}
            continue
        if cur is not None and line.strip():
            cur['paras'].append(line.strip())
    if cur:
        out.append(cur)
    return [c for c in out if lo <= c['num'] <= hi and c['paras']]


def parse_dir(path, lo, hi):
    out = []
    for f in sorted(glob.glob(os.path.join(path, '*.txt'))):
        base = os.path.basename(f)
        m = re.match(r'^第\s*(\d{1,4})\s*章[_\-\s]*(.*)\.txt$', base)
        if not m:
            continue
        num = int(m.group(1))
        if not (lo <= num <= hi):
            continue
        raw = open(f, encoding='utf-8').read().replace('\r\n', '\n')
        lines = [l.rstrip() for l in raw.split('\n')]
        head = HEAD_RE.match(lines[0].strip()) if lines else None
        title = head.group(2).strip() if head else m.group(2).strip()
        paras = [l.strip() for l in lines[1:] if l.strip()]
        out.append({'num': num, 'title': title, 'paras': paras, 'file': f})
    return out


# ---------------------------------------------------------------- 页面操作

def manage_home(cdp, book_id, tab='草稿箱'):
    """打开章节管理页并切到指定 tab。返回可用的连接（跳转可能打断旧 socket）。"""
    cdp.goto(MANAGE % book_id, settle=4.0,
             wait_js="!!document.querySelector('table')", timeout=90)
    cdp = C.revive(cdp, want='chapter-manage')
    for _ in range(2):
        if not click_text(cdp, '我知道了', 'button,div,span,a'):
            break
        time.sleep(1.0)
    kw = DRAFT_HEADER if tab == '草稿箱' else MANAGE_HEADER
    if not switch_tab(cdp, tab, kw):
        print('[!] 未确认切到「%s」（表头未见「%s」）' % (tab, kw))
    return cdp


def press_esc(cdp):
    for typ in ('keyDown', 'keyUp'):
        try:
            cdp.call('Input.dispatchKeyEvent', type=typ, key='Escape', code='Escape',
                     windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
        except Exception:
            pass
    time.sleep(0.4)


def click_tab(cdp, name):
    """点 tab 的文字节点。点外层 DIV 不触发切换（React 监听在 title-text 上）。"""
    b = cdp.js("""(() => {
      const e=[...document.querySelectorAll('.arco-tabs-header-title-text')]
        .find(x => (x.innerText||'').trim() === %s);
      if(!e) return '';
      e.scrollIntoView({block:'center'});
      const r=e.getBoundingClientRect();
      return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});
    })()""" % json.dumps(name))
    if not b:
        return False
    p = json.loads(b)
    cdp.click_at(p['x'], p['y'])
    return True


def switch_tab(cdp, name, header_kw, timeout=40):
    """点 tab 并等到对应表头出现。两个 tab 的表结构不同，靠表头判稳。"""
    click_tab(cdp, name)
    t0 = time.time()
    probe = ("""(() => [...document.querySelectorAll('table')].some(tb =>
                 [...tb.querySelectorAll('th')].some(th =>
                   ((th.innerText||'').indexOf(%s) >= 0))))()""" % json.dumps(header_kw))
    while time.time() - t0 < timeout:
        try:
            if cdp.js(probe) is True:
                time.sleep(1.5)
                return True
        except Exception:
            pass
        time.sleep(1.0)
    return False


# ---------------------------------------------------------------- 分卷筛选

VOL_SEL = """[...document.querySelectorAll('.serial-select, .byte-select')]
  .find(e => /卷/.test((e.innerText||'').trim()) && e.getBoundingClientRect().width > 40)"""


def _vol_box(cdp):
    b = cdp.js("""(() => {const e=%s; if(!e) return '';
        e.scrollIntoView({block:'center'});
        const r=e.getBoundingClientRect();
        return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2),
                               cur:(e.innerText||'').replace(/\\s+/g,' ').trim()});})()""" % VOL_SEL)
    return json.loads(b) if b else None


def _open_vol_dropdown(cdp):
    """展开卷下拉，返回 select 坐标；已展开或点不开时重试（ESC 有时关不掉，会变成 toggle）。"""
    for _ in range(3):
        box = _vol_box(cdp)
        if not box:
            return None
        if cdp.js("document.querySelectorAll('.byte-select-option').length"):
            return box
        cdp.click_at(box['x'], box['y'])
        time.sleep(1.2)
        if cdp.js("document.querySelectorAll('.byte-select-option').length"):
            return box
        time.sleep(0.6)
    return None


def list_volumes(cdp):
    """返回 ([(卷名, x, y)], 当前卷名)。章节管理页**始终按卷筛选**，不迭代就只能看到一卷。"""
    box = _open_vol_dropdown(cdp)
    if not box:
        return [], ''
    opts = json.loads(cdp.js("""(() => {
      const out=[];
      for (const e of document.querySelectorAll('.byte-select-option')) {
        const t=(e.innerText||'').replace(/\\s+/g,' ').trim();
        const r=e.getBoundingClientRect();
        if(!t || r.width<20 || r.height<8) continue;
        out.push([t, Math.round(r.x+r.width/2), Math.round(r.y+r.height/2)]);
      }
      return JSON.stringify(out);
    })()""") or '[]')
    press_esc(cdp)
    return opts, box.get('cur', '')


def select_volume(cdp, name):
    """把卷筛选切到 name；已是该卷则直接返回 True。"""
    cur = (_vol_box(cdp) or {}).get('cur', '')
    if cur == name:
        return True
    box = _open_vol_dropdown(cdp)
    if not box:
        return False
    hit = cdp.js("""(() => {
      const want=%s;
      const e=[...document.querySelectorAll('.byte-select-option')]
        .find(x => (x.innerText||'').replace(/\\s+/g,' ').trim() === want);
      if(!e) return '';
      const r=e.getBoundingClientRect();   // 下拉项已在视口内，别再 scrollIntoView（会把下拉滚没）
      return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});
    })()""" % json.dumps(name))
    if not hit:
        press_esc(cdp)
        return False
    p = json.loads(hit)
    cdp.click_at(p['x'], p['y'])
    for _ in range(20):
        time.sleep(0.6)
        cur = (_vol_box(cdp) or {}).get('cur', '')
        if cur == name:
            time.sleep(1.5)
            return True
    return False


# ---------------------------------------------------------------- 表格读取（含分页）

def _rows_js(header_kw):
    """抓「表头含 header_kw」那张表的全部行，每行是 td 文本数组。"""
    return """(() => {
      const kw=%s;
      const tbs=[...document.querySelectorAll('table')].filter(tb =>
        [...tb.querySelectorAll('th')].some(th => ((th.innerText||'').indexOf(kw) >= 0)));
      if(!tbs.length) return JSON.stringify([]);
      const tb=tbs[tbs.length-1];
      const out=[];
      for (const tr of tb.querySelectorAll('tbody tr')) {
        const tds=[...tr.querySelectorAll('td')].map(td =>
          (td.innerText||'').replace(/\\s+/g,' ').trim());
        if(tds.length>=2 && tds[0]) out.push(tds);
      }
      return JSON.stringify(out);
    })()""" % json.dumps(header_kw)


def _page_btn(cdp, header_kw, page):
    """该表所属分页器里页码为 page 的按钮坐标。分页器常在首屏之外，先 scrollIntoView。"""
    return cdp.js("""(() => {
      const kw=%s, want=String(%d);
      const tbs=[...document.querySelectorAll('table')].filter(tb =>
        [...tb.querySelectorAll('th')].some(th => ((th.innerText||'').indexOf(kw) >= 0)));
      if(!tbs.length) return '';
      const tb=tbs[tbs.length-1];
      const bottom=tb.getBoundingClientRect().bottom;
      const pgs=[...document.querySelectorAll('.arco-pagination')]
        .map(p=>({p:p, d:Math.abs(p.getBoundingClientRect().top-bottom)}))
        .filter(o=>o.d<500).sort((a,b)=>a.d-b.d);
      if(!pgs.length) return '';
      const pg=pgs[0].p;
      for (const e of pg.querySelectorAll('li,button,a,span')) {
        if((e.innerText||'').trim()!==want) continue;
        e.scrollIntoView({block:'center'});
        const r=e.getBoundingClientRect();
        if(r.width<3||r.height<3) continue;
        return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});
      }
      return '';
    })()""" % (json.dumps(header_kw), page))


def table_pages(cdp, header_kw, max_pages=15, settle=2.0):
    """读指定表**全部页**的行。只读第一页会漏章（每页 15 条）。"""
    def grab():
        try:
            return json.loads(cdp.js(_rows_js(header_kw)) or '[]')
        except Exception:
            return []

    rows = grab()
    # 表头先出现、数据后到（Arco 表格异步渲染），空表要多等几秒，别当成「0 条」
    for _ in range(12):
        if rows:
            break
        time.sleep(1.0)
        rows = grab()
    seen, keys = [], set()

    def add(rs):
        n = 0
        for r in rs:
            key = (r[0], r[1] if len(r) > 1 else '')
            if key in keys:
                continue
            keys.add(key)
            seen.append(r)
            n += 1
        return n

    add(rows)
    prev_first = rows[0][0] if rows else ''
    for page in range(2, max_pages + 1):
        b = _page_btn(cdp, header_kw, page)
        if not b:
            break
        pos = json.loads(b)
        cdp.click_at(pos['x'], pos['y'])
        # 等首行真的换掉，别用固定 sleep 赌
        changed = False
        for _ in range(12):
            time.sleep(0.6)
            cur = grab()
            if cur and cur[0][0] != prev_first:
                changed = True
                prev_first = cur[0][0]
                break
        if not changed:
            break
        time.sleep(settle * 0.4)
        if add(grab()) == 0:
            break
    return seen


def draft_list(cdp):
    """草稿箱全部页 → [(名称, 字数), ...]"""
    return [(r[0], r[1] if len(r) > 1 else '') for r in table_pages(cdp, DRAFT_HEADER)]


def chapter_states(cdp, book_id):
    """{章号: {title, status}}，**遍历所有分卷**。

    章节管理页始终带卷筛选（默认停在上次看的那一卷），只读当前卷会把
    别的卷的已发布/待发布章判成「不存在」，导致重复建稿。
    """
    out = {}
    if not switch_tab(cdp, '章节管理', MANAGE_HEADER):
        print('[!] 未能确认章节管理表，跳过状态预检')
        return out
    opts, cur = list_volumes(cdp)
    names = [o[0] for o in opts] or ([cur] if cur else [])
    for name in names:
        if not select_volume(cdp, name):
            print('[!] 切卷失败：%s' % name)
            continue
        for r in table_pages(cdp, MANAGE_HEADER):
            m = HEAD_RE.match(r[0])
            if not m:
                continue
            # 表头：章节名称|字数|错别字|审核状态|发布时间|操作
            status = r[3] if len(r) > 3 else ''
            out[int(m.group(1))] = {'title': m.group(2).strip(), 'status': status.strip(),
                                    'words': r[1] if len(r) > 1 else '',
                                    'time': r[4] if len(r) > 4 else '', 'vol': name}
    return out


def click_at_js(cdp, expr):
    b = cdp.js("""(() => {const e=%s; if(!e) return '';
        const r=e.getBoundingClientRect();
        if(r.width<3||r.height<3) return '';
        return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});})()"""
               % expr)
    if not b:
        return False
    p = json.loads(b)
    cdp.click_at(p['x'], p['y'])
    return True


def click_text(cdp, text, tags='button,div,span,a'):
    b = cdp.js("""(() => {
      const want=%s; const out=[];
      for (const e of document.querySelectorAll(%s)) {
        if (e.children.length>1) continue;
        const t=(e.innerText||e.textContent||'').trim();
        if (t!==want) continue;
        const r=e.getBoundingClientRect();
        if (r.width<4||r.height<4) continue;
        out.push({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2),w:Math.round(r.width)});
      }
      out.sort((a,b)=>a.w-b.w);
      return JSON.stringify(out.slice(0,3));
    })()""" % (json.dumps(text), tags))
    hits = json.loads(b or '[]')
    if not hits:
        return False
    cdp.click_at(hits[0]['x'], hits[0]['y'])
    return True


def open_new_draft(cdp):
    """草稿箱 → 新建草稿 → 返回 (可用连接, 错误)。跳转后要重连。"""
    if not click_text(cdp, '新建草稿', 'button,div,span,a'):
        return None, '未找到「新建草稿」按钮（是否停在章节管理 tab？）'
    time.sleep(1.0)
    cdp = C.revive(cdp, want='/publish/')
    ok = wait_js(cdp, "!!document.querySelector('.ProseMirror')", 45)
    if not ok:
        return None, '新建草稿后编辑器未渲染'
    time.sleep(1.5)
    return cdp, None


def wait_js(cdp, expr, timeout=40, step=0.5):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if cdp.js(expr) is True:
                return True
        except Exception:
            pass
        time.sleep(step)
    return False


def set_input(cdp, expr, value):
    """React 受控 input：清值缓存 + 原生 setter + input/change/blur。

    三个坑都要躲：
      1. 「点击 + Ctrl+A + insertText」在 headless 下会丢焦点，章号框填不进去；
      2. 只做「原生 setter + input 事件」也不够：React 17+ 用 _valueTracker 缓存旧值，
         tracker 认为值没变就**直接跳过 onChange**，state 里始终是空 → 存成「未命名草稿」，
         而 DOM 回读却是对的（**假通过**）；
      3. 不派发 blur，部分受控组件不会提交。
    所以：先 tr.setValue('') 让 React 认为这是一次真实变更，再 setter + input + change + blur。
    """
    return cdp.js("""(() => {
      const e=%s;
      if(!e) return 'no-el';
      const s=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set;
      const tr=e._valueTracker;
      if(tr) tr.setValue('');
      e.focus();
      s.call(e, %s);
      e.dispatchEvent(new Event('input',{bubbles:true}));
      e.dispatchEvent(new Event('change',{bubbles:true}));
      e.dispatchEvent(new Event('blur',{bubbles:true}));
      return e.value;
    })()""" % (expr, json.dumps(str(value))))


def inject_body(cdp, paras, retries=3):
    """正文是 ProseMirror：必须先真实点击编辑器拿到焦点，再用 execCommand。
    插入后按 <p> 数量与净字数双校验，不符重试。"""
    text = '\n'.join(paras)
    want = len(paras)
    want_chars = len(text.replace('\n', ''))
    n = 0
    for _ in range(retries):
        if not click_at_js(cdp, "document.querySelectorAll('.ProseMirror')[0]"):
            time.sleep(1.5)
            continue
        time.sleep(0.4)
        cdp.js("""(() => {
          const el=document.querySelectorAll('.ProseMirror')[0];
          el.focus();
          document.execCommand('selectAll');
          document.execCommand('delete');
          return 1;
        })()""")
        time.sleep(0.5)
        cdp.insert_text(text)
        time.sleep(2.5)
        st = json.loads(cdp.js(r"""(() => {
          const el=document.querySelectorAll('.ProseMirror')[0];
          return JSON.stringify({p: el?el.querySelectorAll('p').length:0,
            chars: el?(el.innerText||'').replace(/\s+/g,'').length:0});
        })()""") or '{}')
        n = st.get('p', 0)
        # 平台常见 p 数 = 段数 + 1（末尾占位空段），所以用「≥ 段数-1」+ 字数双重判定
        if n >= want - 1 and abs(st.get('chars', 0) - want_chars) <= WORD_TOLERANCE:
            return {'p': n, 'chars': st.get('chars'), 'ok': True}
        time.sleep(1.5)
    return {'p': n, 'ok': False}


def set_volume(cdp, vol):
    """把本章归到指定分卷。卷控件在编辑页顶部。"""
    if not vol:
        return 'skipped'
    cur = cdp.js("""(() => {const e=document.querySelector('.publish-header-volume-name');
        return e?e.innerText.trim():'';})()""")
    if cur == vol:
        return 'already'
    if not click_at_js(cdp, "document.querySelector('.publish-header-volume-wrap')"):
        return 'no-widget'
    time.sleep(1.8)
    hit = cdp.js("""(() => {
      const want=%s; const root=document.querySelector('.serial-modal.editor-volume');
      if(!root) return '';
      for (const it of root.querySelectorAll('.editor-volume-list-item-normal')) {
        const s=it.querySelector('span');
        if (s && s.innerText.trim()===want) {
          const r=s.getBoundingClientRect();
          return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});
        }
      }
      return '';
    })()""" % json.dumps(vol))
    if not hit:
        click_text(cdp, '取消')
        return 'volume-not-found'
    p = json.loads(hit)
    cdp.click_at(p['x'], p['y'])
    time.sleep(0.8)
    ok = cdp.js("""(() => {const b=[...document.querySelectorAll('.serial-modal.editor-volume button')]
        .find(x=>(x.innerText||'').trim()==='确定');
        if(!b||b.disabled) return '';
        const r=b.getBoundingClientRect();
        return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});})()""")
    if not ok:
        click_text(cdp, '取消')
        return 'confirm-disabled'
    q = json.loads(ok)
    cdp.click_at(q['x'], q['y'])
    time.sleep(2.0)
    now = cdp.js("""(() => {const e=document.querySelector('.publish-header-volume-name');
        return e?e.innerText.trim():'';})()""")
    return 'ok' if now == vol else 'mismatch:%s' % now


def save_draft(cdp):
    if not click_text(cdp, '存草稿', 'button,div,span,a'):
        return False
    t0 = time.time()
    while time.time() - t0 < 90:
        time.sleep(1.0)
        t = cdp.js('document.body.innerText') or ''
        if '已保存' in t:
            return True
        if '版本冲突' in t:
            click_text(cdp, '继续编辑本地', 'button,div,span,a')
            time.sleep(2.0)
    return False


# ---------------------------------------------------------------- 主流程

def upload_one(cdp, ch, vol):
    cdp, err = open_new_draft(cdp)
    if err:
        return {'ok': False, 'error': err}, cdp

    got_num = set_input(cdp, NUM_EXPR, ch['num'])
    time.sleep(0.5)
    got_title = set_input(cdp, TITLE_EXPR, ch['title'])
    time.sleep(0.8)

    body = inject_body(cdp, ch['paras'])
    vres = set_volume(cdp, vol)
    saved = save_draft(cdp)

    read = json.loads(cdp.js("""(() => {
      const n=%s; const t=%s;
      return JSON.stringify({num:n?n.value:'', title:t?t.value:''});
    })()""" % (NUM_EXPR, TITLE_EXPR)) or '{}')
    return {'ok': saved and body['ok'], 'num': read.get('num') or got_num,
            'title': read.get('title') or got_title, 'body': body,
            'vol': vres, 'saved': saved}, cdp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--book-id', default=CFG.book_id(),
                    help='可省，写在 config.json 的 book_id / 环境变量 FANQIE_BOOK_ID')
    ap.add_argument('--from', dest='frm', type=int, required=True)
    ap.add_argument('--to', dest='to', type=int, required=True)
    ap.add_argument('--file', help='合并版 txt')
    ap.add_argument('--dir', help='单章 txt 目录')
    ap.add_argument('--volume', default=CFG.get('volume') or '',
                    help='目标分卷全名，如「第三卷：中层管理」')
    ap.add_argument('--interval', type=int, default=int(CFG.get('interval') or 45))
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--force', action='store_true', help='后台已有同章号也重传')
    ap.add_argument('--headed', action='store_true', help='开有头浏览器（首次登录用）')
    a = ap.parse_args()
    if not a.book_id:
        ap.error('缺 bookId：命令行给 --book-id，或写进 config.json / FANQIE_BOOK_ID')

    if not a.file and not a.dir:
        raise SystemExit('要么 --file，要么 --dir')

    chapters = (parse_file(a.file, a.frm, a.to) if a.file
                else parse_dir(a.dir, a.frm, a.to))
    if not chapters:
        raise SystemExit('没有解析到任何章节，检查 --from/--to 与文件命名')
    for c in chapters:
        print('[解析] 第%d章 %s | 段 %d' % (c['num'], c['title'], len(c['paras'])))
    if a.dry_run:
        print('--dry-run，不写后台')
        return 0

    cdp = C.boot(headless=not a.headed)
    rc = 0
    try:
        cdp = manage_home(cdp, a.book_id)
        url = cdp.js('location.href') or ''
        if '/login' in url:
            print('!! 掉登录，请用 --headed 打开后扫码：', url)
            return 2
        existing = draft_list(cdp)
        have = set()
        for name, _ in existing:
            m = re.match(r'^第\s*(\d{1,4})\s*章', name)
            if m:
                have.add(int(m.group(1)))
        print('后台草稿箱 %d 条，已存在章号：%s' % (len(existing), sorted(have)))

        # 状态预检：待发布/已发布章不在草稿箱里，只按草稿箱判「缺」会重复建稿
        states = chapter_states(cdp, a.book_id)
        cdp = manage_home(cdp, a.book_id)          # 预检切走了 tab，切回草稿箱
        if states:
            dist = {}
            for v in states.values():
                dist[v['status']] = dist.get(v['status'], 0) + 1
            print('章节管理页 %d 条（已遍历所有分卷），状态分布：%s' % (len(states), dist))

        for ch in chapters:
            st = states.get(ch['num'], {}).get('status', '')
            if st in ('已发布', '待发布', '审核中') and not a.force:
                if st == '待发布':
                    why = '已排定时：编辑页不渲染「存草稿」，草稿通道改不了；先取消定时再传'
                elif st == '已发布':
                    why = '已发布：改稿走 ?enter_from=modifychapter，见 references/modify-published.md'
                else:
                    why = '审核中：等审核结束再动'
                print('[跳过] 第%d章 后台状态=%s（%s）' % (ch['num'], st, why))
                continue
            if ch['num'] in have and not a.force:
                print('[跳过] 第%d章 已在草稿箱' % ch['num'])
                continue
            print('\n=== 上传 第%d章 %s ===' % (ch['num'], ch['title']))
            r, cdp = upload_one(cdp, ch, a.volume)
            print('  表单: %s' % {k: r.get(k) for k in ('num', 'title')})
            print('  正文: %s' % r['body'])
            print('  切卷: %s | 存草稿: %s' % (r['vol'], r['saved']))
            if not r['ok']:
                print('  !! 本章未达标，停止')
                rc = 4
                break
            # 回读确认（分页读全，草稿箱超过 15 条时第 2 页也要读）
            cdp = manage_home(cdp, a.book_id)
            names = [n for n, _ in draft_list(cdp)]
            hit = [n for n in names if re.match(r'^第\s*%d\s*章' % ch['num'], n)]
            print('  回读: %s' % (hit[0] if hit else '未出现'))
            if not hit:
                if any('未命名' in n for n in names):
                    print('  !! 存成了「未命名草稿」——章号/标题没进 React state。')
                    print('     补法：python scripts/verify_draft.py --book-id %s --num %d --fix-title'
                          % (a.book_id, ch['num']))
                else:
                    print('  !! 草稿箱未见本章，停止')
                rc = 6
                break
            have.add(ch['num'])
            # 节流按「墙钟」算：本章实际耗时已占掉一部分，剩余补足 interval
            if a.interval:
                time.sleep(a.interval)
    finally:
        C.close_browser(cdp)
    print('\n退出码:', rc)
    return rc


if __name__ == '__main__':
    sys.exit(main() or 0)
