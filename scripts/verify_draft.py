#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_draft.py — 进编辑页实读草稿，逐项比对「段数 / 净字 / 首末段」

为什么必须进编辑页：
  草稿箱列表那一列「字数」**不可信**——实测同一批章节里，有的比本地净字多 200-600 字，
  有的完全相等，还有提交后长时间不刷新的。只看列表会得出「传坏了」或「传好了」的假结论。

用法
  # 验单章（本地单章 txt 目录）
  python scripts/verify_draft.py --book-id X --num 194 --dir "03-发布版"

  # 验区间（逐章）
  python scripts/verify_draft.py --book-id X --range 190-197 --dir "03-发布版"

  # 草稿存成了「未命名草稿」→ 补章号与标题（编辑页上改得动）
  python scripts/verify_draft.py --book-id X --num 150 --fix-title "造谣"

  # 改了本地稿 → 用本地正文重灌草稿（仅草稿态；已排定时会失败）
  python scripts/verify_draft.py --book-id X --num 194 --dir "03-发布版" --rebody

判定
  段数：平台 p 数 = 本地段数 ± 1（ProseMirror 末尾占位空段）
  净字：平台正文净字 == 本地正文净字（**不含标题行**，本地 txt 首行标题要剥掉）
  首末段：逐字相等
  三项全过 → 退出码 0；有差 → 1；找不到草稿 / 掉登录 → 2
"""
import argparse
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cdp_client as C                                    # noqa: E402
import fanqie_config as CFG                               # noqa: E402
from fanqie_upload_cdp import (                            # noqa: E402
    MANAGE, DRAFT_HEADER, HEAD_RE, click_text, draft_list,
    inject_body, manage_home, parse_dir, parse_file, set_input,
    NUM_EXPR, TITLE_EXPR, switch_tab,
)

EDIT = 'https://fanqienovel.com/main/writer/%s/publish/%s?enter_from=modifydraft'

ROWS_WITH_HREF = """(() => {
  const kw=%s;
  const tbs=[...document.querySelectorAll('table')].filter(tb =>
    [...tb.querySelectorAll('th')].some(th => ((th.innerText||'').indexOf(kw) >= 0)));
  if(!tbs.length) return JSON.stringify([]);
  const tb=tbs[tbs.length-1];
  const out=[];
  for (const tr of tb.querySelectorAll('tbody tr')) {
    const a=tr.querySelector('a[href*="/preview/"]') || tr.querySelector('a[href*="/publish/"]');
    const e=tr.querySelector('a[href*="/publish/"]');     // 官方编辑入口，带 enter_from=modifydraft
    const tds=[...tr.querySelectorAll('td')].map(td => (td.innerText||'').replace(/\\s+/g,' ').trim());
    if(!tds.length || !tds[0]) continue;
    out.push({name:tds[0], words:tds[1]||'',
              href:a?a.getAttribute('href'):'',
              edit:e?e.getAttribute('href'):''});
  }
  return JSON.stringify(out);
})()""" % json.dumps(DRAFT_HEADER)


def draft_index(cdp):
    """{章号: {'name','words','cid','edit'}}。

    ⚠️ 进编辑页必须用行内自带的 `/publish/{cid}/?enter_from=modifydraft` 链接。
    自己拼 `?enter_from=newdraft` 是「**新建草稿**」入口——实测会凭空建出一篇新草稿
    （还会把 profile 里自动保存的旧内容带出来），不是编辑。
    """
    raw = json.loads(cdp.js(ROWS_WITH_HREF) or '[]')
    out = {}
    for r in raw:
        m = HEAD_RE.match(r['name'])
        cid = ''
        for h in (r.get('edit') or '', r.get('href') or ''):
            mm = (re.search(r'/publish/(\d+)', h)
                  or re.search(r'/preview/[^&?]*[&?](\d+)', h)
                  or re.search(r'chapterId=(\d+)', h))
            if mm:
                cid = mm.group(1)
                break
        ent = {'name': r['name'], 'words': r['words'], 'cid': cid, 'edit': r.get('edit') or ''}
        if m:
            out[int(m.group(1))] = ent
        else:
            out[r['name']] = ent
    return out


def enter_url(book_id, ent):
    """优先用行内自带链接；没有才按 cid 拼（modifydraft，不是 newdraft）。"""
    h = (ent or {}).get('edit') or ''
    if h:
        return h if h.startswith('http') else 'https://fanqienovel.com' + h
    return EDIT % (book_id, ent['cid'])


def open_editor(cdp, book_id, ent):
    """进草稿编辑页。优先**点行内编辑链接**（最贴人工操作，SPA 路由不会吞）。"""
    url = enter_url(book_id, ent)
    cid = (ent or {}).get('cid') or ''
    pos = cdp.js("""(() => {
      const want=%s;
      const a=[...document.querySelectorAll('a[href*="/publish/"]')]
        .find(x => (x.getAttribute('href')||'').indexOf(want) >= 0);
      if(!a) return '';
      a.scrollIntoView({block:'center'});
      const r=a.getBoundingClientRect();
      if(r.width<3 || r.height<3) return '';
      return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});
    })()""" % json.dumps(cid)) if cid else ''
    if pos:
        p = json.loads(pos)
        cdp.click_at(p['x'], p['y'])
    else:
        try:
            cdp.call('Page.navigate', url=url)
        except Exception:
            pass
    time.sleep(3.0)
    cdp = C.revive(cdp, want='/publish/', timeout=40, url=url)
    # 版本冲突弹层会吃掉焦点：不进「继续编辑」就 inject / 读值都会是空
    for _ in range(2):
        try:
            if '版本冲突' in (cdp.js('document.body.innerText') or ''):
                click_text(cdp, '继续编辑', 'button,div,span,a')
                time.sleep(2.0)
            else:
                break
        except Exception:
            cdp = C.revive(cdp, want='/publish/')
    # 等编辑器渲染
    for _ in range(40):
        try:
            if cdp.js("!!document.querySelector('.ProseMirror')") is True:
                break
        except Exception:
            cdp = C.revive(cdp, want='/publish/')
        time.sleep(1.0)
    time.sleep(1.2)
    return cdp


def wait_for_chapter(cdp, ch, timeout=30):
    """等编辑页真的把**目标章**渲染出来。

    SPA 打开编辑页时会先短暂显示上一篇的 DOM（或 profile 里的自动保存稿），
    固定 sleep 读到的是过渡态。判据用「首段与本地一致 + 字符数连续两次相同」。
    """
    want = ch['paras'][0] if ch['paras'] else ''
    t0 = time.time()
    last = -1
    while time.time() - t0 < timeout:
        try:
            d = json.loads(cdp.js(r"""(() => {
              const el=document.querySelectorAll('.ProseMirror')[0];
              if(!el) return '{}';
              const ps=[...el.querySelectorAll('p')].map(p=>(p.innerText||'').trim()).filter(Boolean);
              return JSON.stringify({first:ps[0]||'', n:ps.length,
                chars:(el.innerText||'').replace(/\s+/g,'').length});
            })()""") or '{}')
        except Exception:
            d = {}
        if d.get('first') == want and want:
            if d.get('chars') == last:
                return True
            last = d.get('chars')
        time.sleep(1.0)
    return False


def read_editor(cdp):
    return json.loads(cdp.js(r"""(() => {
      const el=document.querySelectorAll('.ProseMirror')[0];
      const num=%s, tit=%s;
      let ps=[];
      if(el){
        ps=[...el.querySelectorAll('p')]
          .map(p=>(p.innerText||'').replace(/\u200b/g,'').trim());
      }
      const nonEmpty=ps.filter(t=>t.length>0);
      const text=el?(el.innerText||''):'';
      return JSON.stringify({
        p: ps.length,
        nonEmpty: nonEmpty.length,
        chars: text.replace(/\s+/g,'').length,
        first: nonEmpty[0]||'',
        last: nonEmpty[nonEmpty.length-1]||'',
        num: num?num.value:'',
        title: tit?tit.value:''
      });
    })()""" % (NUM_EXPR, TITLE_EXPR)) or '{}')


def local_chapter(a, num):
    if a.file:
        for c in parse_file(a.file, num, num):
            if c['num'] == num:
                return c
        return None
    for c in parse_dir(a.dir, num, num):
        if c['num'] == num:
            return c
    return None


def net(paras):
    return len(re.sub(r'\s', '', ''.join(paras)))


def verify_one(cdp, book_id, num, idx, a):
    ent = idx.get(num)
    if not ent:
        print('[X] 第%d章 不在草稿箱' % num)
        return 2, cdp
    if not ent['cid']:
        print('[X] 第%d章 取不到 cid（行内没有 preview/publish 链接）' % num)
        return 2, cdp
    ch = local_chapter(a, num)
    if not ch:
        print('[X] 第%d章 本地没找到对应 txt（检查 --dir/--file 与章号）' % num)
        return 2, cdp

    cdp = open_editor(cdp, book_id, ent)
    loaded = wait_for_chapter(cdp, ch)
    if not loaded:
        print('[!] 编辑页没有渲染出本地第%d章的首段——可能仍在加载，或被 profile 里的自动保存稿覆盖' % num)
    got = read_editor(cdp)
    want_p = len(ch['paras'])
    want_c = net(ch['paras'])

    dp = got.get('p', 0) - want_p
    dc = got.get('chars', 0) - want_c
    ok_p = abs(dp) <= 1
    ok_c = abs(dc) <= 2
    ok_f = (got.get('first', '') == ch['paras'][0])
    ok_l = (got.get('last', '') == ch['paras'][-1])
    ok = ok_p and ok_c and ok_f and ok_l

    print('\n第%d章 %s（cid %s）' % (num, ch['title'], ent['cid']))
    print('  段: 平台 %d / 本地 %d（差 %+d）%s' % (got.get('p', 0), want_p, dp, 'OK' if ok_p else '!!'))
    print('  净字: 平台 %d / 本地 %d（差 %+d）%s' % (got.get('chars', 0), want_c, dc, 'OK' if ok_c else '!!'))
    print('  首段: %s' % ('一致' if ok_f else '不一致'))
    if not ok_f:
        print('    平台: %s' % got.get('first', '')[:60])
        print('    本地: %s' % ch['paras'][0][:60])
    print('  末段: %s' % ('一致' if ok_l else '不一致'))
    if not ok_l:
        print('    平台: %s' % got.get('last', '')[:60])
        print('    本地: %s' % ch['paras'][-1][:60])
    print('  表单: 章号=%r 标题=%r' % (got.get('num', ''), got.get('title', '')))
    if not (got.get('num') or '').strip():
        print('    !! 章号为空——这篇就是「未命名草稿」，可用 --fix-title 补')
    print('  结论: %s' % ('通过' if ok else '**不通过**'))
    return (0 if ok else 1), cdp


def fix_title(cdp, book_id, num, title, idx):
    ent = idx.get(num)
    if not ent:
        # 未命名草稿没有章号，退化为按标题文本找
        for k, v in idx.items():
            if isinstance(k, str) and ('未命名' in k or k.startswith(title[:6])):
                ent = v
                break
    if not ent or not ent.get('cid'):
        print('[X] 找不到可修的草稿（既没有第%d章，也没有未命名草稿）' % num)
        return 2
    cdp = open_editor(cdp, book_id, ent)
    n1 = set_input(cdp, NUM_EXPR, num)
    time.sleep(0.5)
    t1 = set_input(cdp, TITLE_EXPR, title)
    time.sleep(0.8)
    if not click_text(cdp, '存草稿', 'button,div,span,a'):
        print('[X] 编辑页没有「存草稿」——该章可能已排定时（待发布态改不了）')
        return 2
    t0 = time.time()
    while time.time() - t0 < 60:
        time.sleep(1.0)
        if '已保存' in (cdp.js('document.body.innerText') or ''):
            print('[OK] 已保存：第%s章 %s（回读 章号=%r 标题=%r）' % (num, title, n1, t1))
            return 0
    print('[X] 等不到「已保存」')
    return 1


def rebody_one(cdp, book_id, num, ch, idx):
    """用本地正文重灌一**草稿态**章节，然后存草稿。已排定时的章会失败（平台不渲染存草稿）。"""
    ent = idx.get(num)
    if not ent or not ent.get('cid'):
        print('[X] 第%d章 不在草稿箱' % num)
        return 2, cdp
    cdp = open_editor(cdp, book_id, ent)
    r = inject_body(cdp, ch['paras'])
    print('  注入: p=%s ok=%s（本地段 %d）' % (r.get('p'), r.get('ok'), len(ch['paras'])))
    if not r.get('ok'):
        print('[X] 正文没灌进去（多半是版本冲突弹层或已排定时）')
        return 1, cdp
    if not click_text(cdp, '存草稿', 'button,div,span,a'):
        print('[X] 编辑页没有「存草稿」——该章是待发布态，先去后台取消定时')
        return 1, cdp
    t0 = time.time()
    while time.time() - t0 < 60:
        time.sleep(1.0)
        if '已保存' in (cdp.js('document.body.innerText') or ''):
            print('[OK] 第%d章 已保存' % num)
            return 0, cdp
    print('[X] 等不到「已保存」')
    return 1, cdp


def parse_range(s):
    m = re.fullmatch(r'(\d+)\s*-\s*(\d+)', s)
    if not m:
        raise SystemExit('--range 要写成 190-197')
    return list(range(int(m.group(1)), int(m.group(2)) + 1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--book-id', default=CFG.book_id())
    ap.add_argument('--num', type=int)
    ap.add_argument('--range', dest='rng')
    ap.add_argument('--dir', help='本地单章 txt 目录')
    ap.add_argument('--file', help='本地合并 txt')
    ap.add_argument('--fix-title', help='补章号/标题（值＝标题），需配 --num')
    ap.add_argument('--rebody', action='store_true',
                    help='用本地正文重灌草稿（仅草稿态；已排定时会失败）')
    ap.add_argument('--headed', action='store_true')
    a = ap.parse_args()
    if not a.book_id:
        ap.error('缺 bookId')
    if not a.num and not a.rng:
        ap.error('给 --num 或 --range')
    if not a.fix_title and not (a.dir or a.file):
        ap.error('校验模式要给 --dir 或 --file')

    nums = [a.num] if a.num else parse_range(a.rng)
    cdp = C.boot(headless=not a.headed)
    rc = 0
    try:
        cdp = manage_home(cdp, a.book_id, tab='草稿箱')
        if '/login' in (cdp.js('location.href') or ''):
            print('!! 掉登录，用 --headed 扫码')
            return 2
        idx = draft_index(cdp)
        print('草稿箱 %d 条（已含全部页）；待验 %s' % (len(idx), nums))
        if a.fix_title:
            return fix_title(cdp, a.book_id, a.num, a.fix_title, idx)
        for n in nums:
            ch = local_chapter(a, n)
            if not ch:
                print('[X] 第%d章 本地没找到对应 txt' % n)
                rc = 1
                continue
            if a.rebody:
                r, cdp = rebody_one(cdp, a.book_id, n, ch, idx)
                if r:
                    rc = 1
                cdp = manage_home(cdp, a.book_id, tab='草稿箱')
                continue
            r, cdp = verify_one(cdp, a.book_id, n, idx, a)
            if r:
                rc = 1
            cdp = manage_home(cdp, a.book_id, tab='草稿箱')
    finally:
        C.close_browser(cdp)
    print('\n退出码: %d（0=全过 1=有差异 2=找不到/掉登录）' % rc)
    return rc


if __name__ == '__main__':
    sys.exit(main() or 0)
