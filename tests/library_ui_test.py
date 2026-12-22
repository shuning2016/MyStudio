"""真浏览器测素材库页面：新建文件夹、上传、打开详情改名、删除恢复；简单版从素材库选照片。
本机服务 + 内存数据库 + 临时目录，不连外部服务。截图存 /tmp/mv_lib_*.png。运行：python3 tests/library_ui_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import base64, importlib.util, os, sys, tempfile, threading, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
os.environ['MYVIDEO_WORKER'] = '0'
import http.server                      # noqa: E402
import server                           # noqa: E402
import _library as lib                  # noqa: E402
from _mvqueue import LocalDB, LocalBlob  # noqa: E402
from maclib import MacLibrary           # noqa: E402

spec = importlib.util.spec_from_file_location('cdp', os.path.expanduser('~/My Projects/Python projects/MyReader/tests/cdp.py'))
cdp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cdp)
ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


tmp = Path(tempfile.mkdtemp())
server.LOCAL_DB = server.LIB_DB = LocalDB(':memory:')
server.LOCAL_BLOB = LocalBlob(tmp / 'req', tmp / 'out')
server.LIBRARY = MacLibrary(server.LIB_DB, tmp / 'library', server.LOCAL_BLOB.get, find_job=lambda w, j: None, log=print,
                            drop=lambda u: server.LOCAL_BLOB.delete(u))
stop = threading.Event()
threading.Thread(target=server.LIBRARY.loop, args=(stop, 0.3), daemon=True).start()
PORT = 8798
srv = http.server.ThreadingHTTPServer(('127.0.0.1', PORT), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
shot = lambda ws, n: Path(f'/tmp/mv_lib_{n}.png').write_bytes(base64.b64decode(ws.call('Page.captureScreenshot', format='png')['data']))
# 用 canvas 现场画一张 JPG 交给上传函数（等同于用户选了一个文件）
MAKE = """(async()=>{const c=document.createElement('canvas');c.width=640;c.height=480;const g=c.getContext('2d');g.fillStyle='#4FB3A9';g.fillRect(0,0,640,480);
  const b=await new Promise(r=>c.toBlob(r,'image/jpeg',.9));await LIB.upload([new File([b],'鸭川.jpg',{type:'image/jpeg'})]);return 1})()"""

p, ws = cdp.launch(390, 900, 2)
try:
    ws.call('Page.navigate', url=f'http://127.0.0.1:{PORT}/library.html')
    cdp.wait(ws, "document.readyState==='complete'", 20)
    check('新素材库：最外层自动有三个固定分区，排在最前、没有管理按钮', cdp.wait(ws, "[...document.querySelectorAll('.xl-folder.sys')].map(x=>x.textContent.trim().replace(/^\\S+\\s/,'')).join()==='角色,场景,成品'", 10)
          and cdp.ev(ws, "document.querySelectorAll('.xl-folder.sys .more').length") == 0, cdp.ev(ws, "[...document.querySelectorAll('.xl-folder')].map(x=>x.textContent.trim()).join('|')"))
    cdp.ev(ws, "document.querySelector('[data-a=folder]').click();1"); cdp.wait(ws, "!!document.querySelector('dialog [data-k=name]')", 5)
    cdp.ev(ws, "document.querySelector('dialog [data-k=name]').value='日本行';document.querySelector('dialog [data-y]').click();1")
    check('新建文件夹后出现在列表（排在固定分区后面）', cdp.wait(ws, "[...document.querySelectorAll('.xl-folder')].map(x=>x.textContent).join('|').includes('日本行')", 10)
          and cdp.ev(ws, "document.querySelectorAll('.xl-folder')[3]?.textContent.includes('日本行')"))
    cdp.ev(ws, "document.querySelector('[data-a=folder]').click();1"); cdp.wait(ws, "!!document.querySelector('dialog [data-k=name]')", 5)
    cdp.ev(ws, "document.querySelector('dialog [data-k=name]').value='日本行';document.querySelector('dialog [data-y]').click();1"); time.sleep(.8)
    check('重名：弹窗里说明原因，内容不丢', '已经有' in cdp.ev(ws, "document.querySelector('dialog [data-err]').textContent") and cdp.ev(ws, "document.querySelector('dialog [data-k=name]').value") == '日本行')
    cdp.ev(ws, "document.querySelector('dialog [data-n]').click();1")
    cdp.ev(ws, "document.querySelector('[data-f]').click();1"); cdp.wait(ws, "document.querySelector('.xl-crumb b')?.textContent==='日本行'", 5)
    cdp.ev(ws, MAKE)
    check('上传后 Mac 处理好，显示缩略图', cdp.wait(ws, "[...document.querySelectorAll('.xl-item')].some(e=>e.textContent.includes('鸭川')&&e.querySelector('.pic').style.backgroundImage.includes('data:image'))", 20))
    check('390px 下没有横向溢出', not cdp.ev(ws, 'document.documentElement.scrollWidth>innerWidth')); shot(ws, '1_folder')
    cdp.ev(ws, "document.querySelector('.xl-item button').click();1"); cdp.wait(ws, "!!document.querySelector('dialog .prev img')", 10)
    check('详情里能看原图（本机直接读）', cdp.wait(ws, "document.querySelector('dialog .prev img').naturalWidth===640", 10)); shot(ws, '2_detail')
    cdp.ev(ws, "document.querySelector('dialog [data-k=name]').value='鸭川好光线';document.querySelector('dialog [data-save]').click();1")
    check('改名保存', cdp.wait(ws, "document.querySelector('.xl-item .nm')?.textContent==='鸭川好光线'", 10))
    cdp.ev(ws, "document.querySelector('.xl-item button').click();1"); cdp.wait(ws, "!!document.querySelector('dialog [data-del]')", 5)
    cdp.ev(ws, "document.querySelector('dialog [data-del]').click();1"); cdp.wait(ws, "document.querySelectorAll('dialog').length===2", 5)
    cdp.ev(ws, "document.querySelectorAll('dialog')[1].querySelector('[data-y]').click();1")
    check('删除后文件夹里空了', cdp.wait(ws, "!document.querySelector('.xl-item')", 10))
    cdp.ev(ws, "document.querySelector('[data-a=trash]').click();1")
    check('回收站里能看到', cdp.wait(ws, "document.querySelector('.xl-item')?.textContent.includes('鸭川好光线')", 10))
    cdp.ev(ws, "document.querySelector('.xl-item button').click();1"); cdp.wait(ws, "!!document.querySelector('dialog [data-restore]')", 5)
    cdp.ev(ws, "document.querySelector('dialog [data-restore]').click();1"); time.sleep(.8)
    assets = lib.list_assets(server.LIB_DB, '*')['assets']
    check('恢复成功', len(assets) == 1 and assets[0]['name'] == '鸭川好光线')
    aid = assets[0]['id']

    # 简单版：从素材库选照片
    ws.call('Page.navigate', url=f'http://127.0.0.1:{PORT}/simple.html'); cdp.wait(ws, "document.readyState==='complete'", 20); time.sleep(1)
    check('简单版有「从素材库选」', cdp.ev(ws, "!!$('libBtn')") and cdp.ev(ws, "!!document.querySelector('.mode a[href=\"library.html\"]')"))
    cdp.ev(ws, "$('libBtn').click();1"); cdp.wait(ws, "document.querySelector('dialog .xl-folder')", 10)
    cdp.ev(ws, "document.querySelector('dialog [data-f]').click();1"); cdp.wait(ws, "!!document.querySelector('dialog .xl-item button')", 10)
    cdp.ev(ws, "document.querySelector('dialog .xl-item button').click();1"); time.sleep(.3); shot(ws, '3_pick')
    cdp.ev(ws, "document.querySelector('dialog [data-y]').click();1"); time.sleep(.5)
    check('选中的素材变成第 1 张照片', cdp.ev(ws, 'S.photos.length') == 1 and cdp.ev(ws, f"JSON.stringify(payload(true).images[0])") == f'{{"asset":"{aid}","frame":"first"}}')
    check('简单版 390px 不溢出', not cdp.ev(ws, 'document.documentElement.scrollWidth>innerWidth'))
    ws.call('Page.navigate', url=f'http://127.0.0.1:{PORT}/studio.html#library'); cdp.wait(ws, "document.readyState==='complete'", 20)
    check('专业版素材库标签显示同一批素材', cdp.wait(ws, "[...document.querySelectorAll('#libBox .xl-folder')].some(x=>x.textContent.includes('日本行'))", 10))
finally:
    p.kill(); stop.set(); srv.shutdown()
print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)
