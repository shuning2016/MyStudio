"""素材库测试：文件夹 / 文件增删改、回收站、分块上传 → Mac 取下、从生成结果存入、生成时引用素材。
本地 SQLite + 本地 Blob + ffmpeg 现场做的小图小视频，不连外部服务。运行：python3 tests/library_test.py"""
import _cleanup  # noqa: F401,E402  跑完删掉测试建的临时目录
import base64, json, os, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'api'), os.path.join(ROOT, 'tests')]
import _library as lib                       # noqa: E402
from _mvqueue import LocalDB, LocalBlob, check_tables  # noqa: E402
from maclib import MacLibrary                # noqa: E402
from pipeline import ffmpeg_bin              # noqa: E402
from media_fixture import sample_mp4         # noqa: E402

ok = True
def check(name, cond, extra=''):
    global ok; ok &= bool(cond); print(('✅' if cond else '❌'), name, extra)


def raises(fn, exc=(ValueError, LookupError)):
    try:
        fn(); return False
    except exc:
        return True


def jpeg(color='red', size='800x600'):
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / 'a.jpg'
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c={color}:s={size}', '-frames:v', '1', str(f)], check=True)
        return f.read_bytes()


def wav():
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / 'a.wav'
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2', str(f)], check=True)
        return f.read_bytes()


tmp = Path(tempfile.mkdtemp())
db = LocalDB(':memory:')
blob = LocalBlob(tmp / 'req', tmp / 'out')
dropped = []
mac = MacLibrary(db, tmp / 'library', blob.get, find_job=lambda w, j: JOBS.get(j), log=lambda *a: None, drop=lambda u: dropped.extend(u))
JOBS = {}


def upload(data, filename, folder=None, chunk=None):
    chunk = chunk or len(data)
    parts = [lib.put_part(blob, data[i:i + chunk])['url'] for i in range(0, len(data), chunk)]
    a = lib.add_file(db, filename, parts, len(data), folder, local=True)
    mac.tick()
    return lib.get_asset(db, a['id'])


# 1 表名保护
check('素材库两张表在白名单里', not raises(lambda: check_tables('SELECT * FROM MyVideoAsset'), PermissionError))
check('其他表仍然不许碰', raises(lambda: check_tables('SELECT * FROM users'), PermissionError))

# 2 文件夹增删改
trip = lib.add_folder(db, '日本行')
kyoto = lib.add_folder(db, '京都', trip['id'])
music = lib.add_folder(db, '配乐')
check('新建文件夹（含子文件夹）', len(lib.folders(db)) == 3)
check('同一层不能重名', raises(lambda: lib.add_folder(db, '日本行')))
check('不同层可以同名', not raises(lambda: lib.add_folder(db, '京都')))
check('空名字被拒', raises(lambda: lib.add_folder(db, '  ')))
check('改名', lib.edit_folder(db, kyoto['id'], name='京都鸭川')['name'] == '京都鸭川')
check('不能移到自己里面', raises(lambda: lib.edit_folder(db, trip['id'], parent=kyoto['id'])))
check('移动到另一个文件夹', lib.edit_folder(db, kyoto['id'], parent=music['id'])['parent'] == music['id'])
lib.edit_folder(db, kyoto['id'], parent=trip['id'])

# 3 文字素材
p = lib.add_text(db, 'prompt', '鸭川散步', '三人沿河散步，镜头从身后跟拍', trip['id'], note='光线好')
sk = lib.add_text(db, 'skill', '我的运镜', '只用缓慢推镜', None)
check('存提示词和 skill', p['kind'] == 'prompt' and sk['kind'] == 'skill' and p['status'] == 'ready')
check('图片不能当文字存', raises(lambda: lib.add_text(db, 'image', 'x', 'y')))
e = lib.edit_asset(db, p['id'], name='鸭川散步 v2', text='改过的提示词', folder=kyoto['id'])
check('改名字、内容、移动文件夹', e['name'] == '鸭川散步 v2' and e['text'] == '改过的提示词' and e['folder'] == kyoto['id'])
check('搜索能搜到文字内容（跨文件夹）', [a['id'] for a in lib.list_assets(db, q='改过的')['assets']] == [p['id']])
check('搜索里的 % 不当通配符', lib.list_assets(db, q='%')['assets'] == [])

# 4 上传文件：分块 → Mac 取下、读尺寸、做缩略图、删分块
img = upload(jpeg(), 'IMG_0001.JPG', trip['id'], chunk=3000)
check('分块上传的图片存好了', img['status'] == 'ready' and (img['w'], img['h']) == (800, 600) and img['thumb'].startswith('data:image/jpeg'), str((img['status'], img['error'])))
check('原文件在 Mac 的 library/ 里，大小一致', mac.path(img).stat().st_size == img['size'])
check('用完的分块交给删除', len(dropped) >= 2 and all(u.startswith('local:') for u in dropped))
vid = upload(sample_mp4(2, True), 'walk.mp4', kyoto['id'])
check('视频：时长、尺寸、缩略图', vid['status'] == 'ready' and abs(vid['dur'] - 2) < .3 and vid['thumb'], str(vid.get('error')))
aud = upload(wav(), 'piano.wav', music['id'])
check('音频：时长', aud['status'] == 'ready' and aud['kind'] == 'audio' and abs(aud['dur'] - 2) < .3)
bad = upload(b'not a video at all' * 10, 'broken.mp4')
check('坏文件：标失败并说明原因，不会一直转圈', bad['status'] == 'failed' and '打不开' in (bad['error'] or ''), str(bad.get('error')))
check('不收别处的网址当分块', raises(lambda: lib.add_file(db, 'x.jpg', ['https://evil.example/x'], 3)))
check('大小对不上 → 失败', upload_fail := (lambda: (lambda a: (mac.tick(), lib.get_asset(db, a['id']))[1])(
    lib.add_file(db, 'y.jpg', [lib.put_part(blob, jpeg())['url']], 99, local=True)))()['status'] == 'failed')

# 5 换文件
old = mac.path(img).read_bytes()
parts = [lib.put_part(blob, jpeg('blue', '400x300'))['url']]
check('换成别的类型被拒', raises(lambda: lib.replace_file(db, img['id'], 'a.mp4', parts, 1, local=True)))
lib.replace_file(db, img['id'], 'b.jpg', parts, None, local=True); mac.tick()
img2 = lib.get_asset(db, img['id'])
check('换文件：尺寸更新、原文件替换', (img2['w'], img2['h']) == (400, 300) and mac.path(img2).read_bytes() != old)
lib.replace_file(db, img['id'], 'c.jpg', [lib.put_part(blob, b'xx' * 50)['url']], None, local=True); mac.tick()
img3 = lib.get_asset(db, img['id'])
check('换成坏文件：旧文件保留、仍可用、写明原因', img3['status'] == 'ready' and (img3['w'], img3['h']) == (400, 300) and img3['error'])

# 6 删除、回收站、恢复、彻底删除
lib.trash_asset(db, vid['id'])
check('删除后不在列表里', vid['id'] not in [a['id'] for a in lib.list_assets(db, kyoto['id'])['assets']])
check('在回收站里', vid['id'] in [a['id'] for a in lib.list_assets(db, trash=True)['assets']])
check('回收站里的不能被生成引用', raises(lambda: lib.check_refs(db, [{'asset': vid['id']}])))
check('没进回收站不能彻底删除', raises(lambda: lib.purge_asset(db, aud['id'])))
lib.restore_asset(db, vid['id'])
check('恢复回原文件夹', lib.get_asset(db, vid['id'])['folder'] == kyoto['id'])
r = lib.delete_folder(db, trip['id'])
check('删文件夹：连子文件夹一起删，文件进回收站', r == {'folders': 2, 'files': 3} and len(lib.folders(db)) == 2, str(r))
lib.restore_asset(db, vid['id'])
check('文件夹没了，恢复到最外层', lib.get_asset(db, vid['id'])['folder'] is None)
f = mac.path(lib.get_asset(db, img['id'], alive=False))
lib.purge_asset(db, img['id']); mac.tick()
check('彻底删除：原文件和记录都没了', not f.exists() and raises(lambda: lib.get_asset(db, img['id'], alive=False)))
lib.purge_asset(db, p['id'])
check('文字素材彻底删除直接生效', raises(lambda: lib.get_asset(db, p['id'], alive=False)))
lib.trash_asset(db, aud['id']); lib.purge_asset(db, aud['id']); lib.restore_asset(db, aud['id']); mac.tick()
check('排队彻底删除时又恢复了：不删', lib.get_asset(db, aud['id'])['status'] == 'ready' and mac.path(lib.get_asset(db, aud['id'])).exists())
db.q('UPDATE MyVideoAsset SET deleted=? WHERE id=?', [time.time() - 31 * 86400, sk['id']])
mac.cleanup()
check('回收站满 30 天自动清掉', raises(lambda: lib.get_asset(db, sk['id'], alive=False)))

# 7 从生成结果存入（文件已在 Mac 上，不用再传）
seg = tmp / 'J1_kling_1_seg1.mp4'; seg.write_bytes(sample_mp4(2, True))
JOBS['J1'] = {'id': 'J1', 'prompt': '鸭川散步', 'params': {'storyboard': {'title': '鸭川'}},
              'tasks': [{'name': '可灵 V4', 'status': 'done', 'local': str(seg), 'segs': [{'local': str(seg)}]},
                        {'name': 'Veo', 'status': 'failed', 'segs': []}]}
a = lib.save_from_job(db, JOBS['J1'], 0, seg=0, where='local'); mac.tick(); a = lib.get_asset(db, a['id'])
check('生成的一段存进素材库', a['status'] == 'ready' and a['name'] == '鸭川 第1段' and 'J1' in a['source'], str(a.get('error')))
check('没生成好的不能存', raises(lambda: lib.save_from_job(db, JOBS['J1'], 1)))
check('不存在的任务序号被拒', raises(lambda: lib.save_from_job(db, JOBS['J1'], 5)) and raises(lambda: lib.save_from_job(db, JOBS['J1'], -1)))

# 8 生成时引用素材
sk2 = lib.add_text(db, 'skill', '我的画风', '工笔金粉')
m, s = lib.check_refs(db, [{'asset': vid['id'], 'frame': 'last'}, 'data:image/jpeg;base64,xx'], aud['id'], [sk2['id']])
check('引用检查：音乐、skill 写进任务', m['id'] == aud['id'] and s == [{'id': sk2['id'], 'name': '我的画风'}])
check('音乐位置放图片被拒', raises(lambda: lib.check_refs(db, [], vid['id'])))
check('取帧位置只能开头或结尾', raises(lambda: lib.check_refs(db, [{'asset': vid['id'], 'frame': 'middle'}])))
check('视频素材取结尾画面', mac.photo(vid['id'], 'last')[:2] == b'\xff\xd8')
check('音乐素材交出原文件', mac.audio(aud['id'])[1] == 'wav')

from _plan import new_plan_job   # noqa: E402
from _core import estimate      # noqa: E402
job = new_plan_job({'prompt': '散步', 'images': [{'asset': vid['id'], 'frame': 'first'}, 'data:image/jpeg;base64,' + base64.b64encode(jpeg()).decode()],
                    'music_asset': aud['id'], 'skill_assets': [sk2['id']], 'duration': 10}, db, blob)
req = json.loads(blob.get(json.loads(db.q('SELECT request_url FROM MyVideoJob WHERE id=?', [job['id']])[0][0]['request_url'] and
                                      json.dumps(db.q('SELECT request_url FROM MyVideoJob WHERE id=?', [job['id']])[0][0]['request_url']))))
check('任务里存的是素材编号，照片原样', req['images'][0] == {'asset': vid['id'], 'frame': 'first'} and req['images'][1].startswith('data:'))
check('任务记下用自己的音乐和 skill', job['params']['music_asset']['id'] == aud['id'] and job['params']['skill_assets'][0]['id'] == sk2['id'])
e1 = estimate({'tools': ['kling'], 'image_count': 2, 'resolution': '1080p', 'duration': 10, 'ratio': '3:4', 'music_asset': aud['id']})
e2 = estimate({'tools': ['kling'], 'image_count': 2, 'resolution': '1080p', 'duration': 10, 'ratio': '3:4'})
check('用自己的音乐：不收配乐费', e1['music_usd'] == 0 and round(e2['total'] - e1['total'], 2) == 0.06, f"{e1['total']} {e2['total']}")
check('预估含成片复核费', e2.get('review_usd', 0) > 0, str(e2.get('review_usd')))
check('引用回收站里的素材：提交就被拒', raises(lambda: (lib.trash_asset(db, sk2['id']), new_plan_job({'prompt': 'x', 'skill_assets': [sk2['id']]}, db, blob))))

# 9 页面接口：同一个入口
out = lib.handle_get(db, {'folder': ['']})
check('列表接口带文件夹和文件', 'folders' in out and 'assets' in out and all('text' not in x for x in out['assets']))
check('不支持的操作被拒', raises(lambda: lib.handle_post(db, {'op': 'drop_table'})))

print('\n全部通过' if ok else '\n有失败'); sys.exit(0 if ok else 1)
