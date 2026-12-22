"""真浏览器走一遍新流程：素材 → AI 看图写分镜 → 改分镜 → 确认 → 生成 → 配乐成片。
本机服务（server.Handler）+ 内存数据库 + 假 Compass，不花钱。截图存 /tmp/mv_ui_*.png。
运行：python3 tests/ui_flow_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import base64, importlib.util, os, sys, tempfile, threading, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
os.environ['MYVIDEO_WORKER'] = '0'
import http.server                      # noqa: E402
import server                           # noqa: E402
import worker                           # noqa: E402
from _mvqueue import LocalDB, LocalBlob  # noqa: E402
from planner import Planner             # noqa: E402
from fakes import FakeCompassAI, FakeVideo  # noqa: E402
from media_fixture import sample_mp4    # noqa: E402

spec = importlib.util.spec_from_file_location('cdp', os.path.expanduser('~/My Projects/Python projects/MyReader/tests/cdp.py'))
cdp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cdp)

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


tmp = tempfile.mkdtemp()
server.TOKEN, server.BASE = 'tok', 'https://compass.test'
server.LOCAL_DB = LocalDB(':memory:'); server.LIB_DB = server.LOCAL_DB
server.LOCAL_BLOB = LocalBlob(Path(tmp) / 'req', server.OUTS)
ai, vid = FakeCompassAI(people=True), FakeVideo()
get = lambda u: server.LOCAL_BLOB.get(u) if u.startswith('local:') else sample_mp4(2, True)
w = worker.Worker(server.LOCAL_DB, server.LOCAL_BLOB, server.BASE, server.TOKEN, server.OUTS, http_get=get,
                  submit=vid.submit, check=vid.check, poll_s=0.3, check_s=0, log=lambda *a: None,
                  planner=Planner(server.BASE, server.TOKEN, post=ai.post, claude_key='personal', retry_s=0, log=lambda *a: None))
w.compass_reach = lambda: ''   # loop() 会打开「用 Compass 前先查一次」；测试不联网，当作连得上
stop = threading.Event()
threading.Thread(target=w.loop, args=(stop,), daemon=True).start()
PORT = 8797
srv = http.server.ThreadingHTTPServer(('127.0.0.1', PORT), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()


def shot(ws, name):
    Path(f'/tmp/mv_ui_{name}.png').write_bytes(base64.b64decode(ws.call('Page.captureScreenshot', format='png')['data']))


p, ws = cdp.launch(390, 1400, 2)
try:
    ws.call('Page.navigate', url=f'http://127.0.0.1:{PORT}/simple.html')
    cdp.wait(ws, "document.readyState==='complete'", 20); time.sleep(1)
    check('本机模式', cdp.ev(ws, 'MODE') == 'local', cdp.ev(ws, 'MODE'))
    check('空白页隐藏结果和保存按钮', cdp.ev(ws, "$('resCard').hidden && !$('savePrompt').offsetWidth"))
    for width in [320, 375, 696, 768, 1280, 390]:
        ws.call('Emulation.setDeviceMetricsOverride', width=width, height=844, deviceScaleFactor=1, mobile=True)
        check(f'{width}px 模型两行三列、清晰度一行', cdp.ev(ws, """['tools','res','count'].every(id=>{
            const buttons=[...$(id).children], rows=new Set(buttons.map(b=>b.offsetTop));
            return buttons.length===(id==='tools'?6:4) && rows.size===(id==='tools'?2:1) && buttons.every(b=>b.offsetHeight>0 && b.scrollWidth<=b.clientWidth);
        }) && document.documentElement.scrollWidth<=innerWidth"""))
        if width in (390, 1280):
            shot(ws, f'empty_{width}')
    ws.call('Emulation.setDeviceMetricsOverride', width=390, height=1400, deviceScaleFactor=2, mobile=True)
    cdp.ev(ws, 'loadDemo()'); cdp.wait(ws, 'S.photos.length===3', 20)
    cdp.ev(ws, "const t=$('prompt');t.value='二十秒，三幅图转景自然：河边小路，红叶山寺，海边日落';t.dispatchEvent(new Event('input'));1")
    time.sleep(1.5)
    check('工具默认 AI 推荐，显示比例和预览分镜', cdp.ev(ws, "document.querySelector('#tools .on').dataset.k==='' && document.querySelector('#ratio .on').dataset.v==='3:4'") and '预览分镜' in cdp.ev(ws, "$('go').textContent"))
    check('看分镜前显示价格区间', '–' in cdp.ev(ws, "$('est').textContent"), cdp.ev(ws, "$('est').textContent"))
    shot(ws, '1_edit')
    cdp.ev(ws, "$('go').click();1")
    check('分镜写好并显示 2 段可改的文字', cdp.wait(ws, "document.querySelectorAll('#sbBody textarea[data-key]').length===2", 30))
    ws.call('Page.reload', ignoreCache=True)
    check('刷新待确认分镜，恢复三张照片及分镜缩略图', cdp.wait(ws, "typeof CUR!=='undefined' && CUR?.status==='planned' && document.querySelectorAll('#photos .ph').length===3 && document.querySelectorAll('.chip .th[style*=base64]').length===3", 30))
    check('重新看图引用原任务并保留顺序', cdp.ev(ws, "payload(true).images.every((x,i)=>x.draft===CUR.id&&x.index===i)"))
    cdp.ev(ws, "S.photos=['data:,other'];SRC.id=null;SBDONE=null;renderStoryboard(CUR);1")
    check('切换分镜不混入其他任务的照片', cdp.ev(ws, "S.photos.length===3&&S.photos.every(u=>REFS.get(u)?.draft===CUR.id)"))
    cdp.wait(ws, "!$('sbGo').disabled", 10)
    check('推荐可灵并说明理由', '可灵' in cdp.ev(ws, "document.querySelector('.rec').textContent"))
    check('分镜卡列出导演 skill（人物表演）', '人物表演' in cdp.ev(ws, "$('sbBody').textContent"))
    check('照片标签：有人物', cdp.ev(ws, "document.querySelectorAll('.chip .p-red').length") == 3)
    check('确认前没有提交任何视频', vid.calls == [])
    check('分镜标题显示「确认分镜」', cdp.ev(ws, "$('sbTitle').textContent") == '确认分镜')
    cdp.wait(ws, "!$('sbGo').disabled", 10)
    # 看完图后改设置：分镜卡的价格、段落立刻跟着变，不重新看图
    go = lambda: cdp.ev(ws, "$('sbGo').textContent")
    def after(js):
        cdp.ev(ws, js + ';1'); assert cdp.ev(ws, "$('sbGo').disabled"), '改设置后按钮要先锁住'
        cdp.wait(ws, "!$('sbGo').disabled", 10); return go()
    looks = lambda: sum('"photos"' in x and '"title"' in x for x in ai.texts)
    p20, l0 = go(), looks()
    cdp.ev(ws, "document.querySelector('#sbBody textarea[data-key=\"0-1\"]').value='先写了一半';document.querySelector('#sbBody textarea[data-key=\"0-1\"]').dispatchEvent(new Event('input'));1")
    check('改时长 → 价格立刻变，写了一半的分镜不丢', after("document.querySelector('#dur [data-v=\"10\"]').click()") != p20 and cdp.ev(ws, "document.querySelector('#sbBody textarea[data-key=\"0-1\"]').value") == '先写了一半', go())
    after("document.querySelector('#tools [data-k=veo]').click()"); after("document.querySelector('#dur [data-v=\"30\"]').click()")
    check('高级设置换成 Veo、30 秒 → 多出两段空白可写，并说明换了工具', cdp.ev(ws, "document.querySelectorAll('#sbSegs .seg.new').length") == 2 and '你选的' in cdp.ev(ws, "$('sbRec').textContent"))
    cdp.ev(ws, "$('sbCard').scrollIntoView();1"); time.sleep(.3); shot(ws, '2a_live')
    r4 = go(); check('高级设置换 4K → 价格变', after("document.querySelector('#res [data-v=\"4k\"]').click()") != r4, f'{r4} → {go()}')
    after("document.querySelector('#res [data-v=\"480p\"]').click()"); after("document.querySelector('#tools [data-k=\"\"]').click()"); after("document.querySelector('#dur [data-v=\"20\"]').click()")
    check('设置改回去 → 价格和段落都恢复', go() == p20 and cdp.ev(ws, "document.querySelectorAll('#sbSegs .seg').length") == 2, go())
    cdp.ev(ws, "window._p=S.photos.pop();renderPhotos();update();1"); cdp.wait(ws, "!$('sbWarn').hidden", 10)
    check('照片变了 → 提示重新看图并锁住生成', '重新看图' in cdp.ev(ws, "$('sbWarn').textContent") and cdp.ev(ws, "$('sbGo').disabled"))
    after("S.photos.push(window._p);renderPhotos();update()")
    check('从头到尾没有重新看图', looks() == l0)
    check('生成按钮带价格', '$' in cdp.ev(ws, "$('sbGo').textContent"), cdp.ev(ws, "$('sbGo').textContent"))
    cdp.ev(ws, "document.querySelector('#sbBody textarea[data-key=\"1-2\"]').value='我在手机上改的：镜头拉远看到海';document.querySelector('#sbBody textarea[data-key=\"1-2\"]').dispatchEvent(new Event('input'));1")
    cdp.wait(ws, "!$('sbGo').disabled", 10)
    cdp.ev(ws, "$('sbCard').scrollIntoView();1"); time.sleep(0.3); shot(ws, '2_storyboard')
    check('横向不溢出（390px）', not cdp.ev(ws, 'document.documentElement.scrollWidth>innerWidth'))
    cdp.ev(ws, "$('sbGo').click();1"); cdp.wait(ws, "$('confirm').open", 5); time.sleep(0.3); shot(ws, '3_confirm')
    check('确认框列出配乐费用', '配乐' in cdp.ev(ws, "$('planTable').textContent"))
    cdp.ev(ws, "$('ok').click();1")
    check('生成完成', cdp.wait(ws, "CUR&&CUR.status==='done'", 90), str(cdp.ev(ws, 'CUR&&CUR.status')))
    check('改写的分镜交给导演 skill 写提示词', any('我在手机上改的' in x for x in ai.texts if 'Segments to write' in x))
    check('视频模型收到按 skill 写的英文提示词', all(c['prompt'].startswith('SCENE CONTEXT') for c in vid.calls))
    check('结果卡能展开看发给模型的提示词', 'SCENE CONTEXT' in (cdp.ev(ws, "[...document.querySelectorAll('#results details.pr')].find(d=>d.querySelector('summary').textContent.includes('提示词'))?.textContent") or ''))
    check('页面上有可播放的视频', cdp.ev(ws, "!!document.querySelector('#results video')"))
    check('结果卡写着配乐', '配乐' in cdp.ev(ws, "$('results').textContent"))
    cdp.ev(ws, "scrollTo(0,0);1"); time.sleep(0.3); shot(ws, '4_result')
    # 只重做一段：打开对话框 → 报价 → 确认 → 新版本自动选用 → 再换回原片
    check('结果卡有「分段与版本」和重做按钮', cdp.ev(ws, "document.querySelectorAll('[data-redo]').length") == 2)
    n0 = len(vid.calls)
    cdp.ev(ws, "document.querySelector('[data-redo=\"0,1\"]').click();1")
    check('重做对话框给出价格，推荐可灵（照片有人物）', cdp.wait(ws, "$('rdGo').textContent.includes('$')", 15)
          and '推荐' in cdp.ev(ws, "document.querySelector('#rdModes .on').textContent") and '可灵' in cdp.ev(ws, "document.querySelector('#rdModes .on').textContent"))
    cdp.ev(ws, "$('rdNote').value='两人回头挥手';$('rdNote').dispatchEvent(new Event('input'));1"); cdp.wait(ws, "!$('rdGo').disabled", 10); time.sleep(0.2); shot(ws, '5_redo')
    check('对话框 390px 不溢出', not cdp.ev(ws, "$('rdDlg').scrollWidth>$('rdDlg').clientWidth+2"))
    ws.call('Page.reload', ignoreCache=True)
    check('重做弹窗刷新后恢复补充要求且只报价', cdp.wait(ws, "$('rdDlg').open && $('rdNote').value==='两人回头挥手' && !$('rdGo').disabled", 20) and len(vid.calls)==n0)
    cdp.ev(ws, "$('rdGo').click();1")
    check('重做时强调第 2 段及旧版', cdp.wait(ws, "document.querySelector('.redoStatus')?.textContent.includes('第 2 段') && document.querySelector('.redoStatus').textContent.includes('旧版')", 4))
    check('重做完成：第 2 段有两个版本，选中新版本', cdp.wait(ws, "CUR&&CUR.status==='done'&&CUR.tasks[0].segs[1].pick===1", 90), str(cdp.ev(ws, 'CUR&&CUR.status')))
    check('完成后明确提示新成片', cdp.ev(ws, "document.querySelector('.redoStatus.ready')?.textContent.includes('新成片')"))
    check('只多提交了 1 段视频', len(vid.calls) == n0 + 1, str(len(vid.calls) - n0))
    cdp.wait(ws, "!!document.querySelector('[data-pick=\"0,1,0\"]')", 10)
    cdp.ev(ws, "window.confirm=()=>true;document.querySelector('[data-pick=\"0,1,0\"]').click();1")
    check('换回原片（不花钱）', cdp.wait(ws, "CUR&&CUR.status==='done'&&CUR.tasks[0].segs[1].pick===0", 60) and len(vid.calls) == n0 + 1)
    cdp.ev(ws, "document.querySelector('#results details.pr:last-of-type')?.scrollIntoView();1"); time.sleep(0.3); shot(ws, '6_versions')
    # 勾选复核问题 → 重写提示词 → 看、改 → 重做
    import json
    jid = cdp.ev(ws, 'CUR.id'); rows, _ = server.LOCAL_DB.q('SELECT tasks FROM MyVideoJob WHERE id=?', [jid]); ts = json.loads(rows[0]['tasks'])
    ts[0]['review'] = dict(verdict='minor', summary='转景顺畅，第 2 段有瑕疵', frames=20, photos=3, issues=[
        dict(seg=2, t=14.5, severity='high', type='人物', desc='下降途中只剩约 4 位，前一帧还有十余位', fix='保持完整队伍和正常成人比例'),
        dict(seg=2, t=17.5, severity='low', type='物体', desc='水的来源不明', fix='俯身从莲池掬水'), dict(seg=1, t=2, severity='low', type='人物', desc='后排叠影', fix='人物各自清晰')])
    ts[0]['resolution'] = '720p'
    server.LOCAL_DB.q('UPDATE MyVideoJob SET tasks=? WHERE id=?', [json.dumps(ts), jid])
    cdp.ev(ws, "watch(CUR.id);1"); cdp.wait(ws, "document.querySelectorAll('[data-iss]').length===3", 10)
    check('没勾选时按钮不能点', cdp.ev(ws, "document.querySelector('[data-fixopen]').disabled"))
    cdp.ev(ws, "document.querySelector('[data-iss=\"0,0\"]').closest('details').open=true;document.querySelector('[data-iss=\"0,0\"]').click();document.querySelector('[data-iss=\"0,1\"]').click();document.querySelector('.rv [data-iss]').closest('.rv').scrollIntoView();1")
    check('勾两条 → 按钮写明条数', '2 条' in cdp.ev(ws, "document.querySelector('[data-fixopen]').textContent")); time.sleep(.3); shot(ws, '7_pick')
    ws.call('Page.reload', ignoreCache=True)
    check('刷新回到成片，保留两条复核勾选', cdp.wait(ws, f"window.document.querySelectorAll('[data-iss]:checked').length===2 && CUR.id==='{jid}' && $('sbCard').hidden", 15))
    # 自己加一条：取视频当前位置
    cdp.ev(ws, "document.querySelector('#results video').currentTime=3;1"); cdp.wait(ws, "document.querySelector('#results video').currentTime>=3", 5)
    cdp.ev(ws, "document.querySelector('[data-addiss]').click();1")
    check('加问题时自动带上视频现在的位置和所在段', cdp.ev(ws, "document.querySelector('[data-issform] [data-t]').value+'|'+document.querySelector('[data-issform] [data-s]').value") == '3.0|1')
    cdp.ev(ws, "document.querySelector('[data-issform] [data-d]').value='转身太快 <b>看不清</b>';document.querySelector('[data-issform]').scrollIntoView({block:'center'});1"); time.sleep(.2); shot(ws, '7b_add')
    cdp.ev(ws, "document.querySelector('[data-issform] [data-ok]').click();1")
    check('加上后自动勾选，按钮变成 3 条，文字不当网页代码', cdp.wait(ws, "document.querySelector('[data-fixopen]')?.textContent.includes('3 条')", 10) and cdp.ev(ws, "document.querySelector('.mine').textContent.includes('<b>看不清</b>')"))
    cdp.ev(ws, "document.querySelector('.mine').scrollIntoView({block:'center'});1"); time.sleep(.2); shot(ws, '7c_mine')
    cdp.ev(ws, "document.querySelector('[data-addiss]').click();document.querySelector('[data-issform] [data-t]').value='';document.querySelector('[data-issform] [data-s]').value='1';document.querySelector('[data-issform] [data-d]').value='第一幕佛珠太大\\n几个场景转场不自然';document.querySelector('[data-issform] [data-ok]').click();1")
    check('写「第一幕」却选了第 2 段：先问记到哪', cdp.wait(ws, "!!document.querySelector('[data-rok]')", 10) and cdp.ev(ws, "[...document.querySelectorAll('[data-r]')].map(x=>x.value).join()") == '0,all')
    cdp.ev(ws, "document.querySelector('[data-issform]').scrollIntoView({block:'center'});1"); time.sleep(.2); shot(ws, '7d_route')
    cdp.ev(ws, "document.querySelector('[data-rok]').click();1")
    check('确认后各记到各的段（转场两段都有）', cdp.wait(ws, "CUR.tasks[0].my_issues?.length===4", 10) and cdp.ev(ws, "CUR.tasks[0].my_issues.slice(1).map(x=>x.seg).join()") == '0,0,1')
    for _ in range(3):
        n = cdp.ev(ws, "CUR.tasks[0].my_issues.length"); cdp.ev(ws, "window.confirm=()=>true;document.querySelector(`[data-deliss=\"0,${CUR.tasks[0].my_issues.slice(-1)[0].id}\"]`).click();1"); cdp.wait(ws, f"CUR.tasks[0].my_issues.length==={n - 1}&&document.querySelectorAll('[data-deliss]').length==={n - 1}", 10)
    cdp.ev(ws, "document.querySelector('[data-fixopen]').click();1")
    check('对话框只带有问题的第 2 段，勾选带过来，两个价格都有', cdp.wait(ws, "!$('rdWrite').disabled", 10) and cdp.ev(ws, "document.querySelectorAll('#rdDlg [data-k]:checked').length") == 3
          and '第 2 段' in cdp.ev(ws, "document.querySelector('#rdBody h2').textContent") and '$' in cdp.ev(ws, "$('rdWrite').textContent+$('rdGo').textContent"))
    cdp.ev(ws, "document.querySelectorAll('#rdDlg [data-k]').forEach(c=>c.click());1"); time.sleep(.6)
    check('全不选、也没写要求 → 两个按钮都锁住', cdp.ev(ws, "$('rdWrite').disabled&&$('rdGo').disabled"))
    cdp.ev(ws, "document.querySelector('#rdDlg [data-k]').click();1"); cdp.wait(ws, "!$('rdWrite').disabled", 10); time.sleep(.2); shot(ws, '8_dialog'); n0 = len(vid.calls)
    cdp.ev(ws, "$('rdWrite').click();1")
    check('新提示词写好、可以改，还没重做视频', cdp.wait(ws, "!!document.querySelector('[data-fixp]')&&!document.querySelector('[data-fixgo]').disabled", 60) and len(vid.calls) == n0)
    cdp.ev(ws, "document.querySelector('[data-fix]').scrollIntoView();1"); time.sleep(.3); shot(ws, '9_fix')
    tri = cdp.ev(ws, "document.querySelector('[data-fix]').textContent")
    check('每条问题下面列出：依据、原句、新句、中文说明', cdp.ev(ws, "document.querySelectorAll('.tri').length") >= 1 and cdp.ev(ws, "document.querySelectorAll('.tri del').length>0&&document.querySelectorAll('.tri ins').length>0") and '依据' in tri and '一字未动' in tri, tri[:200])
    check('补丁卡片 390px 不溢出', not cdp.ev(ws, 'document.documentElement.scrollWidth>innerWidth'))
    cdp.ev(ws, "window._t=document.createElement('div');_t.className='rv tiny';_t.innerHTML=triHtml({triage:[{n:1,at:4.5,desc:'爸爸被切掉',cause:'image',why:'末帧里没有爸爸',todo:'换成横屏 4:3',edits:[]},{n:2,at:3.5,desc:'妈妈没咬到',cause:'not_real',why:'3.6 秒咬到了',todo:'',edits:[]}],missed:[]},{ratio_changed:false});document.querySelector('[data-fix]').append(_t);_t.scrollIntoView();1"); time.sleep(.2); shot(ws, '9a_useless')
    check('全是改文字没用的：明说，并给出该怎么办', '多半还是一样' in cdp.ev(ws, '_t.textContent') and '换成横屏' in cdp.ev(ws, '_t.textContent') and '看错' in cdp.ev(ws, '_t.textContent'))
    cdp.ev(ws, '_t.remove();1')
    cdp.ev(ws, "document.querySelector('[data-fixedit]').click();document.querySelector('[data-fixp]').value+=' MORE GOLD LIGHT';document.querySelector('[data-fixedit]').click();1")
    check('自己改的字也标成“新加的”', cdp.ev(ws, "[...document.querySelectorAll('[data-dfbox] ins')].some(x=>x.textContent.includes('MORE GOLD LIGHT'))"))
    cdp.ev(ws, "renderJob(CUR);1")
    check('刷新结果后保留手改内容和高亮', cdp.ev(ws, "document.querySelector('[data-fixp]').value.includes('MORE GOLD LIGHT') && [...document.querySelectorAll('[data-dfbox] ins')].some(x=>x.textContent.includes('MORE GOLD LIGHT'))"))
    cdp.wait(ws, "!document.querySelector('[data-fixgo]').disabled", 10)
    ws.call('Page.reload', ignoreCache=True)
    check('整页刷新后仍在修改同一成片，不重复生成', cdp.wait(ws, f"document.querySelector('[data-fixp]')?.value.includes('MORE GOLD LIGHT') && CUR.id==='{jid}' && !$('resCard').hidden && $('sbCard').hidden && !document.querySelector('[data-fixgo]').disabled", 15) and len(vid.calls)==n0)
    d = json.loads(cdp.ev(ws, '''JSON.stringify((()=>{const t=document.createElement('div');t.innerHTML=diffHtml("ACTION\\nThe monk turns fast and walks to the pond.\\nSame line.\\nLIGHT\\nWarm sun.","ACTION\\nThe monk turns slowly and walks to the pond.\\nSame line.\\nLIGHT\\nWarm sun.\\nNew line <i>x</i>.");
      return {ins:[...t.querySelectorAll('ins')].map(x=>x.textContent),del:[...t.querySelectorAll('del')].map(x=>x.textContent),txt:t.textContent,tag:!!t.querySelector('i')}})())'''))
    check('对比：只标出变了的词和新加的行', d['ins'] == ['slowly', 'New line <i>x</i>.'] and d['del'] == ['fast'] and '改了 2 处' in d['txt'] and not d['tag'], str(d))
    pair = Path('/tmp/mvtest/pair.json')
    if pair.exists():   # 有真实改写样本时截图看效果
        cdp.ev(ws, "window._b=document.querySelector('[data-dfbox]').innerHTML;const[a,b]=" + pair.read_text() + ";document.querySelector('[data-dfbox]').innerHTML=diffHtml(a,b);bindDiff(document);document.querySelector('[data-fix]').scrollIntoView();1"); time.sleep(.3); shot(ws, '9b_real')
        print('   真实样本：', cdp.ev(ws, "document.querySelector('[data-dfbox]').textContent.slice(0,40)"))
    cdp.ev(ws, "document.querySelector('[data-fixp]').value+=' USER EDIT';document.querySelector('[data-fixgo]').click();1")
    check('提示词确认后明确显示生成视频', cdp.wait(ws, "document.querySelector('.meta .redoStatus')?.textContent.includes('新提示词生成')", 4))
    check('用改过的提示词重做', cdp.wait(ws, "CUR.status==='done'&&CUR.tasks[0].segs[1].takes.length===3&&!CUR.tasks[0].fix", 90) and vid.calls[-1]['prompt'].endswith('USER EDIT') and len(vid.calls) == n0 + 1)
    cdp.wait(ws, "document.querySelector('#results').textContent.includes('版本3')", 10)
    check('新片段已自动拼入，能直接预览', cdp.ev(ws, "document.querySelector('.clipBox').textContent.includes('已自动拼入') && document.querySelector('.clipPlay').dataset.clip==='0,1,2'"))
    cdp.ev(ws, "document.querySelector('.clipPlay').click();1")
    check('弹窗播放所选版本', cdp.ev(ws, "$('clipDlg').open && $('clipDlg').querySelector('video').getAttribute('src')===CUR.tasks[0].segs[1].takes[2].url"))
    cdp.ev(ws, "$('clipClose').click();1")
    check('「查看提示词」显示现在用的这一版', cdp.ev(ws, "$('results').textContent.includes('USER EDIT')"))
    # 变清晰
    w.share = lambda d: 'https://blob.test/x'; w.unshare = lambda u: None
    fl = lambda: cdp.ev(ws, "document.querySelector('.flow').textContent")
    check('流程区：在「检查修改 · 第 3 轮」，给出修改和定稿两个按钮，没有变清晰', '第3轮' in fl() and '定稿 →' in fl() and not cdp.ev(ws, "!!document.querySelector('[data-hd]')"), fl())
    cdp.ev(ws, "document.querySelector('.flow').scrollIntoView();1"); time.sleep(.3); shot(ws, '9c_flow_review')
    cdp.ev(ws, "window.confirm=()=>true;document.querySelector('[data-flow=\"0,final\"]').click();1")
    check('定稿 → 修改区收起，下一步是变清晰', cdp.wait(ws, "CUR.tasks[0].final&&document.querySelector('.flow .on')?.textContent==='变清晰'", 10) and not cdp.ev(ws, "!!document.querySelector('[data-redo]')") and '720p' in fl(), fl())
    cdp.ev(ws, "document.querySelector('.flow').scrollIntoView();1"); time.sleep(.3); shot(ws, '9d_flow_final')
    cdp.ev(ws, "document.querySelector('.flow [data-hd]').click();1"); cdp.wait(ws, "$('rdDlg').open&&!!$('hdGo')", 10); time.sleep(.3); shot(ws, '10_hd')
    check('变清晰：默认选专业放大并带价格', '专业放大' in cdp.ev(ws, "document.querySelector('#hdO .on').textContent") and '$' in cdp.ev(ws, "$('hdGo').textContent"))
    cdp.ev(ws, "$('hdGo').click();1")
    check('放大完成，页面自动播放高清版', cdp.wait(ws, "CUR.status==='done'&&CUR.tasks[0].hd?.[0].status==='done'&&document.querySelector('#results video').src.includes('_hd1')", 60), cdp.ev(ws, "JSON.stringify(CUR.tasks[0].hd)"))
    cdp.ev(ws, "document.querySelector('#results').scrollIntoView();1"); time.sleep(.3); shot(ws, '11_hd_done')
    cdp.ev(ws, "document.querySelector('[data-view]').click();1")
    check('可以切回原来的成片', cdp.ev(ws, "!document.querySelector('#results video').src.includes('_hd1')"))
    cdp.ev(ws, "document.querySelector('[data-view]').click();1")
    check('高清版做好 → 最后一步：保存（会存高清版）', cdp.wait(ws, "document.querySelector('.flow .on')?.textContent==='保存'", 10) and '高清版' in fl(), fl())
    cdp.ev(ws, "api('/api/redo',{op:'saved',id:CUR.id,n:0,hd:0}).then(r=>{CUR=r;renderJob(r);});1")
    check('存好后显示 ✓，五步都打勾', cdp.wait(ws, "document.querySelector('.flow').textContent.includes('✓ 已存进素材库')", 10) and cdp.ev(ws, "document.querySelectorAll('.flow li.ok').length") == 5)
    cdp.ev(ws, "document.querySelector('.flow').scrollIntoView();1"); time.sleep(.3); shot(ws, '11b_flow_saved')
    cdp.ev(ws, "document.querySelector('[data-flow=\"0,reopen\"]').click();1")
    check('继续修改 → 回到检查修改，分段重做又能用', cdp.wait(ws, "!CUR.tasks[0].final&&!!document.querySelector('[data-redo]')", 10))
    check('390px 不溢出', not cdp.ev(ws, 'document.documentElement.scrollWidth>innerWidth'))
    # 480p 提示
    cdp.ev(ws, "document.querySelector('#res [data-v=\"480p\"]').click();document.querySelector('#tools [data-k=\"\"]')?.click();1")
    check('自动模式 + 480p：说明没真人用 Seedance', '没有真人' in cdp.ev(ws, "$('resHint').textContent"))
    cdp.ev(ws, "document.querySelector('#tools [data-k=\"kling\"]').click();1")
    check('选 480p 时提醒只有 Seedance 省钱，可一键切换', not cdp.ev(ws, "$('resHint').hidden") and cdp.ev(ws, "!!$('useSd')"))
    cdp.ev(ws, "$('useSd').click();1"); check('一键切到 Seedance', cdp.ev(ws, 'S.tools.join()') == 'seedance')
    cdp.ev(ws, "$('tools').scrollIntoView({block:'center'});1"); time.sleep(.5); shot(ws, '12_480p')
    # 刷新页面后打开一单待确认的分镜：设置回到那一单的，仍可随便改
    from _plan import new_plan_job
    j = new_plan_job({'prompt': '海边', 'images': [], 'duration': 12, 'ratio': '9:16', 'sound': 'silent', 'tools': ['veo']}, server.LOCAL_DB, server.LOCAL_BLOB)
    ws.call('Page.reload', ignoreCache=True)
    check('有其他待确认分镜时刷新仍回到当前成片', cdp.wait(ws, f"!!document.querySelector('#results video') && CUR.id==='{jid}' && $('sbCard').hidden", 15))
    row = f"""document.querySelector('#history [data-id="{j["id"]}"]')"""
    assert cdp.wait(ws, '!!'+row, 10)
    cdp.ev(ws, row + '.click();1')
    assert cdp.wait(ws, f"CUR.id==='{j['id']}' && CUR.status==='planned'", 30)
    ws.call('Page.reload', ignoreCache=True)
    cdp.wait(ws, "CUR&&CUR.status==='planned'&&$('sbGo')&&!$('sbGo').disabled", 40)
    check('刷新后打开待确认的分镜：设置还原', cdp.ev(ws, "[S.dur,S.ratio,S.sound,S.tools.join(),$('prompt').value].join('|')") == '12|9:16|silent|veo|海边', str(cdp.ev(ws, "[S.dur,S.ratio,S.sound,S.tools.join(),$('prompt').value].join('|')")))
    a0 = go(); check('还原后改设置照样生效', after("document.querySelector('#dur [data-v=\"5\"]').click()") != a0, f'{a0} → {go()}')
    cdp.ev(ws, "$('prompt').value='山里看雪';$('prompt').dispatchEvent(new Event('input'));1"); cdp.wait(ws, "!!$('sbRewrite')", 10); cdp.ev(ws, "$('sbRewrite').click();1")
    check('想法改了 → 一键按新想法重写，不重新看图', cdp.wait(ws, "CUR&&CUR.status==='planned'&&CUR.prompt==='山里看雪'&&$('sbGo')&&!$('sbGo').disabled", 40) and looks() == l0 + 1)
    check('这一轮页面没有横向溢出', not cdp.ev(ws, 'document.documentElement.scrollWidth>innerWidth'))
    # 开始新视频
    cdp.wait(ws, "!$('sbCard').hidden&&!!document.querySelector('#sbCard [data-new]')", 20)
    old = cdp.ev(ws, 'CUR.id'); n_jobs = len(server.LOCAL_DB.q('SELECT id FROM MyVideoJob', [])[0])
    cdp.ev(ws, "window.confirm=()=>true;document.querySelector('#sbCard [data-new]').click();1"); time.sleep(.5)
    check('开始新视频：分镜和结果收起，想法、照片清空，清晰度回到 480p', cdp.ev(ws, "$('sbCard').hidden&&$('resCard').hidden&&!$('prompt').value&&!S.photos.length&&S.res==='480p'&&!S.tools.length&&CUR===null"))
    check('原来那单还在「我的视频」里', cdp.wait(ws, f"[...document.querySelectorAll('.hrow')].some(b=>b.dataset.id==='{old}')", 10))
    time.sleep(.3); shot(ws, '13_new')
    ws.call('Page.reload', ignoreCache=True); cdp.wait(ws, "document.readyState==='complete'", 20); time.sleep(3)
    check('刷新后仍是空白的新视频，不会自动打开上一单', cdp.ev(ws, "CUR===null&&$('resCard').hidden&&$('sbCard').hidden"))
    cdp.ev(ws, "loadDemo();1"); cdp.wait(ws, 'S.photos.length===3', 20); cdp.ev(ws, "$('go').click();1")
    check('能正常开始新的一单', cdp.wait(ws, f"CUR&&CUR.id!=='{old}'&&CUR.status==='planned'", 40) and len(server.LOCAL_DB.q('SELECT id FROM MyVideoJob', [])[0]) == n_jobs + 1)
finally:
    p.kill(); stop.set(); srv.shutdown()
    rows, _ = server.LOCAL_DB.q('SELECT id FROM MyVideoJob', [])
    for r in rows:
        for f in server.OUTS.glob(r['id'] + '*'):
            f.unlink()
print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)
