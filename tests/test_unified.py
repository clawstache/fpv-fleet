import subprocess
from fastapi.testclient import TestClient


def test_session_transaction(client, vault_dir):
    path = '/api/drones/demo-5in/tunes'
    session: dict = dict(version=1, stage=3, name='Bench', notes=['note'] * 8, checks=[[False]*3]*8, tests=[])
    record = dict(id='first', stage=2, created='2024-02-29T10:20:30Z', setting='baseline', before='A',
                  after='B', observation='Bench note', heat='Normal', outcome='Keep')
    session['tests'] = [record, {**record, 'id': 'second', 'created': '2024-02-29T10:20:30.123Z',
                                 'log': {'filename': 'bench.bbl', 'logIndex': 1}}]
    for invalid in ['02/29/2024', '2023-02-29T10:20:30Z', '2024-02-29T24:00:00Z', '0000-01-01T00:00:00Z']:
        bad = client.post(path, json={**session, 'tests': [record, {**record, 'created': invalid}]})
        assert bad.status_code == 400 and 'tests.1.created' in bad.json()['error']
    assert client.post(path, json={}).status_code == 400
    assert client.post(path, content=b'x' * 1048577).status_code == 400
    res = client.post(path, json=session)
    assert res.status_code == 200, res.text
    name = res.json()['file']
    assert client.get(path).json() == [name]
    assert client.get(f'{path}/{name}').json() == session
    files = subprocess.check_output(['git', '-C', vault_dir, 'diff', '--name-only', 'HEAD^', 'HEAD'],text=True).splitlines()
    assert len(files) == 2 and f'tunes/demo-5in/{name}' in files
    note = vault_dir / next(f for f in files if f.endswith('.md'))
    assert name in note.read_text()
    note.write_text(note.read_text() + 'pending')
    assert client.post(path,json=session).status_code == 409
    assert note.read_text().endswith('pending') and client.get(path).json() == [name]
    assert client.get('/api/drones/missing/tunes').status_code == 404


def test_unified_reads(client):
    for path in ('dashboard','spend','setup','usb','qr','drones/demo-5in/workspace','parts/d5-frame','batteries/6S-1300-A'):
        res = client.get('/api/'+path)
        assert res.status_code == 200, (path,res.text)
    data = client.get('/api/drones/demo-5in/workspace').json()
    a,b = data['snapshots'][:2]
    assert client.get('/api/drones/demo-5in/diff',params=dict(a=a,b=b)).status_code == 200
    assert data['lint'] and data['tuning'] and data['overview']


def test_spa_serving(settings, tmp_path, monkeypatch):
    from app.main import create_app
    ui = tmp_path / 'ui'
    ui.mkdir(); (ui/'index.html').write_text('shell'); (ui/'sw.js').write_text('worker')
    monkeypatch.setenv('FLEET_UI_DIR',str(ui))
    with TestClient(create_app(settings)) as c:
        assert c.get('/').text == c.get('/ui/tune').text == 'shell'
        assert c.get('/sw.js').headers['cache-control'] == 'no-cache'
        assert 'Fleet' in c.get('/classic/').text
        assert c.get('/api/missing').status_code == c.get('/missing.js').status_code == 404
        assert 'OpenAPI schema' in c.get('/api/docs').text
        assert c.get('/api/fleet').headers['cache-control'] == 'no-store'


def test_unified_writes(client):
    p = '/api/drones/demo-5in'
    def post(path, **data):
        r = client.post(path,json=data)
        assert r.status_code == 200, (path,r.text)
        return r.json()
    post(p+'/checklist/preflight/add', text='Inspect propellers')
    post(p+'/checklist/reset')
    post('/api/repairs/R-0001/title', title='Bench inspection')
    post('/api/repairs/R-0001/parts', part='d5-frame')
    post('/api/sites/home-field', lat=1, lon=2)
    post('/api/batteries/6S-1300-A/edit', brand='Test brand')
    assert client.get('/api/batteries/6S-1300-A').json()['brand'] == 'Test brand'
    res = client.post(p+'/photos', files={'photo':('bench.png', b'fixture')}, data={'caption':'Bench photo','repair':'R-0001'})
    assert res.status_code == 200
    ws = client.get(p+'/workspace').json()
    assert 'Bench photo' in ws['captions'].values() and ws['photos']
    assert 'Bench photo' in client.get('/api/repairs/R-0001').json()['body']
    result = post(p+'/remap',snap=ws['snapshots'][0],target_board='TEST',uarts='UART1,UART2',msp='UART1',rx='UART2')
    assert 'text' in result and 'warnings' in result
    resp=client.post('/api/flights',data=dict(drone='demo-5in',minutes='2',outcome='drop'),files={'edgetx_log':('test.csv',b'time\n0\n')})
    assert resp.status_code==200 and resp.json()['repair_url']
    flight=client.get('/api'+resp.json()['url']).json()
    assert flight['duration_s']==120 and flight['files']==['test.csv']
    assert client.post('/api/shopping/recheck').status_code==400
    for path in ('phase2','shopping','snapshot-console'):
        assert client.get('/api/'+path).is_success


def test_unified_auth(settings,tmp_path,monkeypatch):
    from app.main import create_app
    ui=tmp_path/'release'; (ui/'assets').mkdir(parents=True)
    (ui/'index.html').write_text('shell'); (ui/'assets/test.js').write_text('script')
    public = ['registerSW.js', 'sw.js', 'workbox-Ab12cd34.js', 'manifest.webmanifest', 'icon.svg',
              'pidtuna-wordmark.svg', 'tunawaves.svg']
    for name in public + ['release.json', 'private.svg', 'assets/index-Ab12cd34.js']:
        (ui/name).write_text(name)
    monkeypatch.setenv('FLEET_UI_DIR',str(ui)); settings.token='qa'
    with TestClient(create_app(settings),follow_redirects=False) as c:
        assert c.get('/').status_code==303
        assert c.get('/login').text=='shell' and c.get('/assets/test.js').text=='script'
        assert c.get('/classic/').status_code==303 and c.get('/api/dashboard').status_code==401
        for name in public:
            r = c.get('/' + name)
            assert r.text == name and r.headers['cache-control'] == 'no-cache'
        assert c.get('/assets/index-Ab12cd34.js').headers['cache-control'] == 'public, max-age=31536000, immutable'
        assert c.get('/private.svg').status_code == c.get('/release.json').status_code == 303
        assert c.get('/api/dashboard').headers['cache-control'] == 'no-store'
        assert c.post('/login',data={'token':'qa','next':'/'}).status_code==303
        for name in ['index.html', 'release.json', 'assets/test.js']:
            assert c.get('/' + name).headers['cache-control'] == 'no-cache'
        assert c.get('/api/dashboard').status_code==200


def test_pending_note_and_dashboard(client, vault_dir, monkeypatch):
    path = '/api/drones/demo-5in/workspace'
    ws = client.get(path).json()
    assert ws['dirty'] is False
    note = vault_dir / ws['note']
    note.write_text(note.read_text() + '\n## Open issues\nprivate-issue-sentinel\n### Nested\nsubsection\n## Changelog\nchange-sentinel\n## Kept\nvisible-sentinel\n')
    ws = client.get(path).json()
    assert ws['dirty'] is True and 'visible-sentinel' in ws['overview']
    assert 'private-issue-sentinel' not in ws['overview'] and 'change-sentinel' not in ws['overview']
    assert client.get('/api/dashboard').json()['running'] is False
    monkeypatch.setattr(client.app.state.ctx.runner, 'running', lambda: object())
    dash = client.get('/api/dashboard').json()
    assert dash['running'] is True and ws['note'] in dash['dirty']


def test_commit_failure_is_not_success(client, vault_dir):
    # A real Git lock, on the disposable fixture copy only.
    (vault_dir / '.git/index.lock').touch()
    res = client.post('/api/repairs/R-0001/title', json={'title': 'Uncommitted'})
    assert res.status_code == 500 and 'not committed' in res.json()['error']
    assert 'Uncommitted' in (vault_dir / 'repairs/R-0001.md').read_text()
