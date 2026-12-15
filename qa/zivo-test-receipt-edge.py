"""Add/remove only the Zivo Test receipt URL, with preflight and automatic rollback."""
import os,re,stat,subprocess,sys,tempfile
from pathlib import Path
host='zivo-api.duckdns.org'
route='/zivo-pilot/receipt-preflight'
canonical='/api/v2/payment/webhook'
config=Path('/etc/nginx/sites-enabled/zivo-named-preview').resolve(strict=True)
begin='    # BEGIN ZIVO TEST RECEIPT PROBE\n'
end='    # END ZIVO TEST RECEIPT PROBE\n'
marker=re.compile(re.escape(begin)+r'.*?'+re.escape(end),re.S)

def cmd(*args):
    return subprocess.run(args,check=True,text=True,capture_output=True,timeout=12).stdout
def http(path,port=None,post=True):
    args=['curl','-sS','--max-time','5','-o','/dev/null','-w','%{http_code}']
    if post: args+=['-d','{}']
    if port is None: args+=['--resolve',f'{host}:443:127.0.0.1',f'https://{host}{path}']
    else: args+=[f'http://127.0.0.1:{port}{path}']
    return cmd(*args)
def replace(data):
    s=config.stat()
    fd,temp=tempfile.mkstemp(dir=config.parent,prefix='.zivo-qa-')
    try:
        with os.fdopen(fd,'wb') as f:
            os.fchmod(f.fileno(),stat.S_IMODE(s.st_mode))
            os.fchown(f.fileno(),s.st_uid,s.st_gid)
            f.write(data); f.flush(); os.fsync(f.fileno())
        os.replace(temp,config)
    finally:
        if os.path.exists(temp): os.unlink(temp)

if os.geteuid() or config.name!='zivo-named-preview' or config.parent not in (Path('/etc/nginx/sites-available'),Path('/etc/nginx/sites-enabled')):
    sys.exit('Unexpected Nginx target. No changes made.')
op=sys.argv[1] if len(sys.argv)>1 else ''
orig=config.read_bytes()
src=orig.decode('utf-8')
if op=='add' and len(sys.argv)==3:
    port=int(sys.argv[2])
    if not 1024<=port<=65535 or route in src or marker.search(src) or http(route,port)!='401':
        sys.exit('Receiver or route preflight failed. No changes made.')
    anchor=re.compile(r'^([ \t]*location[ \t]+=[ \t]+'+re.escape(canonical)+r'[ \t]*\{[^\n]*\n)',re.M)
    if len(anchor.findall(src))!=1 or 'listen 443 ssl;' not in src:
        sys.exit('Unexpected canonical location. No changes made.')
    fragment=begin+f'''    location = {route} {{
        if ($request_method != POST) {{ return 405; }}
        client_max_body_size 64k;
        access_log off;
        proxy_connect_timeout 2s;
        proxy_read_timeout 5s;
        proxy_pass http://127.0.0.1:{port};
    }}
'''+end
    out=anchor.sub(lambda m:fragment+m.group(1),src,count=1)
    if marker.sub('',out)!=src: sys.exit('Diff outside the test route. No changes made.')
elif op=='remove' and len(sys.argv)==2:
    out,n=marker.subn('',src)
    if n!=1: sys.exit('No unique test route to remove. No changes made.')
else: sys.exit('Use add PORT or remove.')
new=out.encode()
baseline=(http('/api/health',post=False),http(canonical))
if baseline!=('200','401'):
    sys.exit('Existing health/webhook behavior unexpected. No changes made.')
cmd('nginx','-t')
if config.read_bytes()!=orig:sys.exit('Concurrent Nginx change. No changes made.')
try:
    replace(new)
    cmd('nginx','-t')
    cmd('systemctl','reload','nginx')
    if (http('/api/health',post=False),http(canonical))!=baseline or http(route)!=('401' if op=='add' else '404'):
        raise RuntimeError('post-check')
except Exception:
    if config.read_bytes()==new:
        replace(orig)
        cmd('nginx','-t')
        cmd('systemctl','reload','nginx')
        sys.exit('Test route change rolled back.')
    sys.exit('Concurrent Nginx change. Check configuration before proceeding.')
print('TEST RECEIVER HTTPS 401; EXISTING HEALTH 200 AND WEBHOOK 401' if op=='add' else 'TEST RECEIVER REMOVED; EXISTING ROUTES UNCHANGED')
