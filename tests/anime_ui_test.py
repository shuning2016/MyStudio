"""真浏览器走一遍动画故事页面：写故事 → 改分镜 → 看画面、标记重画 → 选模型生成 → 成片 → 换模型再做。
本机服务 + 内存数据库，Mac 那边的结果直接写进数据库，不连外部服务。截图 /tmp/mv_anime_*.png。运行：python3 tests/anime_ui_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import base64, importlib.util, json, os, sys, tempfile, threading, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
os.environ['MYVIDEO_WORKER'] = '0'
import http.server                      # noqa: E402
import server                           # noqa: E402
import _library as lib                  # noqa: E402
from _mvqueue import LocalDB, LocalBlob  # noqa: E402
from media_fixture import sample_mp4    # noqa: E402
spec = importlib.util.spec_from_file_location('cdp', os.path.expanduser('~/My Projects/Python projects/MyReader/tests/cdp.py'))
cdp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cdp)
ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


server.TOKEN, server.BASE = server.TOKEN or 'x', server.BASE or 'https://compass.test'
tmp = Path(tempfile.mkdtemp()); db = server.LOCAL_DB = server.LIB_DB = LocalDB(':memory:'); server.LOCAL_BLOB = LocalBlob(tmp / 'req', tmp / 'out')
me = server.my_lib(); root = lib.add_folder(me, '卡通人物')['id']
for n in ('小明_C_正面', '小明_C_校服', '小红_C_正面', '阿花_C_正面', '小明_A_正面'):
    lib._insert(me, 'image', n, root, 'ready', ext='jpg')
SC = {n: lib._insert(me, 'image', n, lib.section(me, '场景'), 'ready', ext='jpg', note='晴天')['id'] for n in ('海边 C 手绘', '泳<b>池 C 手绘', '泳池 A 精致3D')}
PORT = 8797
srv = http.server.ThreadingHTTPServer(('127.0.0.1', PORT), server.Handler); threading.Thread(target=srv.serve_forever, daemon=True).start()
shot = lambda ws, n: Path(f'/tmp/mv_anime_{n}.png').write_bytes(base64.b64decode(ws.call('Page.captureScreenshot', format='png')['data']))
PIX = 'data:image/svg+xml;base64,' + base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90"><rect width="160" height="90" fill="#4FB3A9"/></svg>').decode()
job = lambda: json.loads(db.q("SELECT params FROM MyVideoJob ORDER BY created DESC LIMIT 1")[0][0]['params'])
status = lambda: db.q("SELECT status FROM MyVideoJob ORDER BY created DESC LIMIT 1")[0][0]['status']


def mac(st, fn=lambda p: None, tasks=None, err=None):
    r = db.q("SELECT id, params FROM MyVideoJob ORDER BY created DESC LIMIT 1")[0][0]; p = json.loads(r['params']); fn(p)
    db.q('UPDATE MyVideoJob SET status=?, params=?, updated=?, error=? WHERE id=?', [st, json.dumps(p), time.time(), err, r['id']])
    if tasks is not None: db.q('UPDATE MyVideoJob SET tasks=? WHERE id=?', [json.dumps(tasks), r['id']])


def wide(ws): return cdp.ev(ws, 'document.documentElement.scrollWidth>innerWidth')


p_, ws = cdp.launch(375, 812, 2)
try:
    ws.call('Page.navigate', url=f'http://127.0.0.1:{PORT}/anime.html'); cdp.wait(ws, "document.readyState==='complete'", 20)
    cdp.ev(ws, "window.alert=m=>{window.LAST=m};window.confirm=()=>true;1")
    check('角色自动从素材库读出来', cdp.wait(ws, "document.querySelectorAll('#cast .who').length===3", 10))
    check('375px 故事页不溢出', not wide(ws)); shot(ws, '1')
    cdp.ev(ws, "$('go').click();1"); check('没写故事有提示', cdp.wait(ws, "(window.LAST||'').includes('故事')", 5))
    cdp.ev(ws, "$('oStyle').children[1].click();1"); check('换画风，角色跟着换', cdp.wait(ws, "document.querySelectorAll('#cast .who').length===1", 10))
    cdp.ev(ws, "$('oStyle').children[0].click();1"); cdp.wait(ws, "document.querySelectorAll('#cast .who').length===3", 10)
    check('场景默认自动选，不用点', cdp.ev(ws, "$('scenes').hidden&&$('sceneHint').textContent.includes('2 个场景里挑')&&$('oScene').querySelector('.on').textContent==='自动选'"), cdp.ev(ws, "$('sceneHint').textContent"))
    cdp.ev(ws, "$('oScene').children[1].click();$('story').value='x';window.LAST='';$('go').click();1")
    check('我来选：列出这个画风的场景；没选就提醒', cdp.wait(ws, "(window.LAST||'').includes('先点选')", 5) and cdp.ev(ws, "!$('scenes').hidden&&document.querySelectorAll('#scenes [data-s]').length===2&&$('scenes').textContent.includes('泳<b>池')")); check('375px 选场景不溢出', not wide(ws)); shot(ws, '1b')
    cdp.ev(ws, "document.querySelector('#scenes [data-s]').click();1"); check('点了就选上', '选了 1 个' in cdp.ev(ws, "$('sceneHint').textContent"))
    cdp.ev(ws, "$('oScene').children[2].click();1"); check('全部新画：说清楚', '由 AI 新画' in cdp.ev(ws, "$('sceneHint').textContent") and cdp.ev(ws, "$('scenes').hidden"))
    cdp.ev(ws, "$('oScene').children[0].click();document.querySelectorAll('.who.on').forEach(x=>x.click());1")
    cdp.ev(ws, "document.querySelector('#cast .who').click();$('story').value='阿花偷吃饼干';$('go').click();1")
    check('提交后显示进度', cdp.wait(ws, "!$('wait').hidden&&$('c1').hidden", 10) and status() == 'plan_queued' and len(job()['who']) == 1 and job()['scene_mode'] == 'auto' and len(job()['roster']['scene_pool']) == 2 and 'scenes' not in job()['roster'], str(job().get('who')))

    sb = dict(title='找<b>饼干</b>', style='暖', music_zh='轻快', music='x', props='六块饼干', cast=[dict(name='小明', outfit='校服')], locs=[dict(id='L1', name='客厅', desc='有沙发的客厅，窗在左边')], items=[dict(id='P1', name='彩<b>钻', desc='七彩'), dict(id='P2', name='盘子', desc='白色')],
              shots=[dict(sec=5, loc='L1', who=['小明'], frame='站着', action='抬头', cam='中景', line='小明：饼干呢？'), dict(sec=4, loc='L1', who=['小红', '阿花'], frame='坐着', action='摇尾巴', cam='近景', line=''),
                     dict(sec=4, loc='L1', who=[], frame='空盘', action='碎屑滚落', cam='特写', line='')])
    mac('planned', lambda p: p.update(storyboard=sb))
    check('分镜自动出来', cdp.wait(ws, "document.querySelectorAll('.shot').length===3", 15))
    check('分镜页看得到场景、能换', cdp.ev(ws, "document.querySelectorAll('#bs [data-swap]').length===1&&$('bs').textContent.includes('AI 新画')&&document.querySelector('[data-swap]').options.length===3"))
    p0 = cdp.ev(ws, "$('dr').textContent"); cdp.ev(ws, "const w=document.querySelector('[data-swap]');w.value=w.options[0].value;w.onchange();1")
    check('换成素材库的：镜头跟着换、少收一张画图费、提醒改文字', cdp.ev(ws, "SB.locs.length===1&&!!SB.locs[0].asset&&SB.shots.every(s=>s.loc===SB.locs[0].id)&&$('bs').textContent.includes('记得一起改')") and cdp.ev(ws, "$('dr').textContent") != p0); check('375px 换场景不溢出', not wide(ws)); shot(ws, '2b')
    cdp.ev(ws, "const w2=document.querySelector('[data-swap]');w2.value='new';w2.onchange();1")
    check('换回 AI 新画：价格恢复，编号还是 L1', cdp.ev(ws, "SB.locs[0].id==='L1'&&!SB.locs[0].asset") and cdp.ev(ws, "$('dr').textContent") == p0)
    mac('planned', lambda p: p.update(storyboard=dict(sb, plot_missing=['阿花对<b>别的狗</b>：吵架'], need_sec=45, plot=[dict(who='阿花', does='吵架', to='别的狗', ok=False, shots=[])]))); cdp.ev(ws, "watch(J.id);1")
    check('分镜页：漏掉的情节、建议加秒数都写出来', cdp.wait(ws, "$('c2').textContent.includes('阿花对<b>别的狗</b>：吵架')&&$('c2').textContent.includes('建议加到 45 秒')", 15))
    cdp.ev(ws, "const e=document.querySelector('[data-ex=\"1\"]');e.value='一只棕色柴犬，路人';e.oninput();const l=document.querySelector('[data-la=\"0\"]');l.value='1.5';l.oninput();SB.shots[0].end='坐下';1")
    check('配角、说话时刻能改', cdp.ev(ws, "SB.shots[1].extras.length===2&&SB.shots[0].line_at===1.5"))
    cdp.ev(ws, "document.querySelector('[data-bt=kling]').click();1"); k_ = cdp.ev(ws, "$('dr').textContent"); cdp.ev(ws, "document.querySelector('[data-bt=muse]').click();1")
    check('先选模型：Muse 不收结束画面的钱', k_ != cdp.ev(ws, "$('dr').textContent") and '不画结束画面' in cdp.ev(ws, "$('bt').textContent"), k_)
    cdp.ev(ws, "SB.shots[0].end='';drawBoard();$('bt').scrollIntoView({block:'center'});1"); check('375px 新增内容不溢出', not wide(ws)); shot(ws, '2c'); cdp.ev(ws, "document.querySelector('.shot').scrollIntoView();1"); shot(ws, '2d')
    check('标题里的标签不会被执行', cdp.ev(ws, "!document.querySelector('#c2 h2 b')")); check('375px 分镜页不溢出', not wide(ws)); shot(ws, '2')
    cdp.ev(ws, "const x=document.querySelector('[data-s=\"0\"][data-k=line]');x.value='小明：谁吃的？';x.oninput();document.querySelector('[data-w=\"2\"][data-n=阿花]').click();document.querySelector('[data-del=\"1\"]').click();1")
    check('改字幕、加人、删镜头都留着', cdp.ev(ws, "SB.shots.length===2&&SB.shots[0].line==='小明：谁吃的？'&&SB.shots[1].who[0]==='阿花'"))
    check('关键道具列出来，名字里的标签不执行', cdp.ev(ws, "document.querySelectorAll('[data-item]').length===2&&document.querySelector('#c2').textContent.includes('关键道具：彩<b>钻')"))
    cdp.ev(ws, "SB.shots[0].end_who=['小明'];const y=document.querySelector('[data-s=\"0\"][data-k=action]');y.value='小明走开';y.oninput();document.querySelector('[data-noitem=\"1\"]').click();1")
    check('改了动作，旧的「最后谁还在」作废；不要的道具能去掉', cdp.ev(ws, "!('end_who' in SB.shots[0])&&SB.items.length===1"))
    check('价格跟着镜头数和道具数变', '0.39' in cdp.ev(ws, "$('dr').textContent"), cdp.ev(ws, "$('dr').textContent"))
    cdp.ev(ws, "$('dr').click();1"); check('提交画图', cdp.wait(ws, "J.status==='draw_queued'", 10) and len(job()['frames']) == 2 and job()['storyboard']['shots'][0]['line'] == '小明：谁吃的？')

    v = lambda **k: dict(url=PIX, local='x', problems=[], **k)
    def half(p): p['plates']['P1'].update(v=[v()], status='done'); p['plates']['L1'].update(v=[v()], status='done'); p['frames'][0].update(v=[v()], status='done'); p['frames'][1]['status'] = 'drawing'
    mac('drawing', half); check('画一张出来一张', cdp.wait(ws, "$('c3').textContent.includes('已画好 1/2')", 15)); shot(ws, '3')
    def full(p): p['frames'][1].update(v=[dict(v(), problems=['阿花画小了']), v()], pick=1, status='done')
    mac('drawn', full); check('画完后报价五个模型（含自己的 Muse 账号）', cdp.wait(ws, "[...document.querySelectorAll('.tool')].filter(x=>x.textContent.includes('$')).length===5&&!$('mk').disabled", 15), cdp.ev(ws, "$('c3')?.innerText.slice(-200)"))
    check('375px 画面页不溢出', not wide(ws)); shot(ws, '4')
    cdp.ev(ws, "document.querySelector('#c3 [data-open=P1]').click();1"); cdp.wait(ws, "$('dl').open", 5)
    check('道具定稿图能点开、能重画，没有「存为场景」', cdp.ev(ws, "$('dl').querySelector('h2').textContent==='彩<b>钻'&&!$('dl').querySelector('[data-plate]')&&!!$('dl').querySelector('[data-mark]')")); cdp.ev(ws, "$('dl').close();1")
    cdp.ev(ws, "document.querySelector('#c3 [data-open=\"1\"]').click();1"); cdp.wait(ws, "$('dl').open", 5)
    cdp.ev(ws, "document.querySelector('#dl [data-k=\"0\"]').click();document.querySelector('#dl [data-take]').click();1")
    check('大图里能把 AI 的意见填进去', cdp.ev(ws, "$('nt').value") == '阿花画小了'); shot(ws, '5')
    cdp.ev(ws, "document.querySelector('#dl [data-use]').click();1"); check('换回旧版本', cdp.wait(ws, "!$('dl').open&&J.params.frames[1].pick===0", 10))
    cdp.ev(ws, "document.querySelector('#c3 [data-open=\"0\"]').click();$('nt').value='眼镜没画';document.querySelector('#dl [data-mark]').click();1")
    check('标记后按钮变成重画', cdp.wait(ws, "$('rd')?.textContent.includes('重画 1 张')", 5), cdp.ev(ws, "$('rd')?.textContent||''"))
    cdp.ev(ws, "$('rd').click();1"); check('重画提交，带着意见', cdp.wait(ws, "J.status==='draw_queued'", 10) and job()['frames'][0]['note'] == '眼镜没画' and job()['frames'][1]['status'] == 'done')
    mac('drawn', lambda p: p['frames'][0].update(v=[v(), v()], pick=1, status='done', note='')); cdp.wait(ws, "$('mk')&&!$('mk').disabled", 15)
    check('画面页把有问题的图列出来', cdp.wait(ws, "$('pbs').textContent.includes('第 2 镜：阿花画小了')", 10)); cdp.ev(ws, "$('pbs').scrollIntoView();1"); shot(ws, '5b')
    cdp.ev(ws, "document.querySelector('[data-t=kling]').click();$('mk').click();1"); cdp.wait(ws, "$('cf').open", 5)
    check('生成前确认价格，提醒有问题的图', '可灵' in cdp.ev(ws, "$('cfP').textContent") and '1 张图' in cdp.ev(ws, "$('cfP').textContent"), cdp.ev(ws, "$('cfP').textContent"))
    cdp.ev(ws, "$('cfY').click();1"); check('生成任务排队', cdp.wait(ws, "J.status==='queued'", 10) and job()['tools'] == ['kling'] and job()['subs'] is True)

    t = json.loads(db.q("SELECT tasks FROM MyVideoJob")[0][0]['tasks'])
    t[0]['status'] = 'running'; t[0]['segs'][0].update(status='done', task_id='a'); t[0]['segs'][1].update(status='running', task_id='b'); mac('running', tasks=t)
    check('看得到每镜进度', cdp.wait(ws, "$('c4').textContent.includes('已完成 1/2 镜')", 15)); shot(ws, '6')
    f = tmp / 'out' / 'v.mp4'; f.parent.mkdir(exist_ok=True); f.write_bytes(sample_mp4(2))
    t[0].update(status='done', video='/nope.mp4', actual_duration=9, review=dict(summary='整体流畅')); mac('done', tasks=t)
    check('成片、AI 检查、三个去处', cdp.wait(ws, "!!document.querySelector('#c4 video')&&$('c4').textContent.includes('整体流畅')&&!!document.querySelector('#c4 [data-back]')", 15)); check('375px 成片页不溢出', not wide(ws)); shot(ws, '7')
    # 质检闭环（2026-12-22）：待处理 → 问题清单、每镜报价、勾选后按问题重做；试拍停下 → 等你决定
    import copy
    keep = copy.deepcopy(t); bad = copy.deepcopy(t)
    bad[0].update(qc='needs_fix', qc_note='第 1 段：脸<b>变了', review=dict(verdict='redo', summary='有硬伤', model='claude-opus-5-5', issues=[
        dict(seg=1, t=1.5, frames=[1.5], severity='high', type='人物', desc='脸<b>变了', fix='保持脸型'), dict(seg=2, t=6, frames=[6], severity='low', type='画风', desc='稍暗', fix='亮一点')]))
    for s_ in bad[0]['segs']: s_['status'] = 'done'
    mac('needs_fix', tasks=bad); cdp.ev(ws, 'watch(J.id);1')
    check('待处理：写明状态、结论标签、每条的镜、时间、描述、建议；严重的默认勾上', cdp.wait(ws, "$('c4').textContent.includes('AI 检查发现问题，待处理')", 15) and cdp.ev(ws, "document.querySelectorAll('.iss li').length===2&&document.querySelectorAll('[data-aiss]:checked').length===1&&$('c4').textContent.includes('第 1 镜 · 1.5 秒')&&$('c4').textContent.includes('建议：保持脸型')&&!document.querySelector('.iss b b')&&!$('steps').children[3].classList.contains('ok')"))
    check('每镜重做报价', cdp.wait(ws, "/第 1 镜约 \\$/.test($('aq').textContent)&&!$('aq').textContent.includes('第 2 镜')", 10), cdp.ev(ws, "$('aq').textContent")); check('375px 待处理不溢出', not wide(ws))
    cdp.ev(ws, "document.querySelector('.iss').scrollIntoView();1"); shot(ws, '7b')
    cdp.ev(ws, "document.querySelectorAll('[data-aiss]')[1].click();1"); check('多勾一条，报价跟着多一镜', cdp.wait(ws, "$('aq').textContent.includes('第 2 镜约')", 10))
    cdp.ev(ws, "document.querySelectorAll('[data-aiss]')[1].click();document.querySelector('[data-afix]').click();1"); cdp.wait(ws, "$('cf').open", 10)
    check('按问题重做前确认价格', '重做第 1 镜' in cdp.ev(ws, "$('cfP').textContent") and '$' in cdp.ev(ws, "$('cfP').textContent"), cdp.ev(ws, "$('cfP').textContent"))
    cdp.ev(ws, "$('cfY').click();1"); check('按问题重做排队，带着勾选的问题', cdp.wait(ws, "J.status==='redo_queued'", 10) and [len(x.get('takes') or []) for x in cdp.ev(ws, 'J.tasks[0].segs')] == [2, 1] and cdp.ev(ws, "J.tasks[0].segs[0].takes[1].issues[0].desc") == '脸<b>变了', cdp.ev(ws, "[J.status,window.LAST,$('cf').open,busy].join('|')"))
    held = copy.deepcopy(t); held[0].update(status='held', video=None, review=None, scout=dict(seg=0, state='ask', tries=2, issues=['人物：脸变了'])); held[0]['segs'][0]['status'] = 'done'; held[0]['segs'][1]['status'] = 'held'
    mac('held', tasks=held); cdp.ev(ws, 'watch(J.id);1')
    n_sc = 3 if held[0].get('tool') == 'museapp' else 2
    check('试拍有问题：等你决定，写明试了几次；我的 Muse 多一个「改好再试一次」', cdp.wait(ws, f"$('c4').textContent.includes('等你决定')&&$('c4').textContent.includes('已经试了 2 次')&&document.querySelectorAll('[data-scout]').length==={n_sc}", 15), held[0].get('tool')); check('375px 等你决定不溢出', not wide(ws)); shot(ws, '7c')
    cdp.ev(ws, "document.querySelector('[data-scout=\"1\"]').click();1"); check('照样拍完：剩下的重新排队', cdp.wait(ws, "J.status==='queued'&&J.tasks[0].segs[1].status==='queued'", 10))
    mac('needs_fix', tasks=bad); jid_ = cdp.ev(ws, 'J.id'); ws.call('Page.navigate', url=f'http://127.0.0.1:{PORT}/simple.html#job={jid_}')
    check('照片视频页：待处理标签、每段报价按钮，留在这页', cdp.wait(ws, "location.pathname.includes('simple')&&/约 \\$/.test(document.querySelector('[data-qcfix]')?.textContent||'')", 15) and cdp.ev(ws, "$('results').textContent.includes('AI 检查发现问题，待处理')&&[...$('results').querySelectorAll('.pill')].some(x=>x.textContent==='待处理')")); check('375px 照片视频页待处理不溢出', not wide(ws)); shot(ws, '7d')
    cdp.ev(ws, "document.querySelector('[data-qcfix]').click();1"); check('点开重做框，问题已勾好', cdp.wait(ws, "$('rdDlg').open&&$('rdBody').querySelectorAll('[data-k]:checked').length===1", 10))
    mac('done', tasks=keep); ws.call('Page.navigate', url=f'http://127.0.0.1:{PORT}/anime.html#job={jid_}'); cdp.wait(ws, "location.pathname.includes('anime')&&typeof J!=='undefined'&&J?.status==='done'&&!!document.querySelector('#c4 [data-back]')", 15)
    cdp.ev(ws, "window.confirm=()=>true;1")
    old = cdp.ev(ws, 'J.id'); cdp.ev(ws, "document.querySelector('#c4 [data-back]').click();1")
    check('换模型再做：复制一份回到画面', cdp.wait(ws, f"J.id!=='{old}'&&J.status==='drawn'&&!$('c3').hidden&&$('c4').hidden", 10))
    cdp.ev(ws, "document.querySelector('[data-new]').click();1"); check('开始新动画，旧的在列表里', cdp.wait(ws, "!$('c1').hidden&&document.querySelectorAll('[data-j]').length===2", 10), cdp.ev(ws, "$('hist').innerText"))
    ws.call('Emulation.setDeviceMetricsOverride', width=1200, height=900, deviceScaleFactor=1, mobile=False); time.sleep(.4); shot(ws, '8'); check('电脑宽度不溢出', not wide(ws))
    ws.call('Page.navigate', url=f'http://127.0.0.1:{PORT}/simple.html#job={old}'); check('做完的动画能在照片视频页继续重做', cdp.wait(ws, "location.pathname.includes('simple')&&document.readyState==='complete'&&!!document.querySelector('video')", 15)); shot(ws, '9')
finally:
    p_.kill()
print('全部通过' if ok else '有失败'); sys.exit(0 if ok else 1)
