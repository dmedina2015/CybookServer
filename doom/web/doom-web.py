#!/usr/bin/env python3
import http.server
import mmap
import os
import time
from urllib.parse import urlparse, parse_qs

FB_W, FB_H = 320, 200
FB_PIXELS = FB_W * FB_H
FB_PAL = 768
FB_TOTAL = FB_PIXELS + FB_PAL
PORT = 8080

KEY = {
    "ArrowLeft": 0xAC, "ArrowRight": 0xAE, "ArrowUp": 0xAD, "ArrowDown": 0xAF,
    "ControlLeft": 0xA3, "ControlRight": 0xA3, "Space": 0xA2,
    "ShiftLeft": 0xB6, "ShiftRight": 0xB6, "Enter": 13, "Escape": 27, "Tab": 9,
    "KeyA": 0xA0, "KeyD": 0xA1, "Comma": 0x2C, "Period": 0x2E,
    "KeyY": ord("y"), "KeyN": ord("n"), "Backspace": 0x7F,
}
for i in range(1, 8):
    KEY["Digit%d" % i] = ord(str(i))

PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>DOOM - Cybook</title>
<style>
html,body{margin:0;background:#111;height:100%;overflow:hidden;font-family:monospace}
#wrap{position:fixed;inset:0;display:flex;align-items:center;justify-content:center;flex-direction:column}
canvas{image-rendering:pixelated;width:min(100vw,960px);height:auto;background:#000;outline:none;border:1px solid #333}
#hud{color:#888;font-size:12px;margin-top:6px;text-align:center;padding:0 8px}
</style></head>
<body><div id="wrap"><canvas id="c" width="320" height="200" tabindex="0"></canvas>
<div id="hud">Setas: andar/girar · A/D: strafe · Ctrl: atirar · Espaço: usar/abrir · Shift: correr · 1-7: armas · Tab: mapa · Esc/Enter: menu — clique na tela se o teclado não responder</div></div>
<script>
const W=320,H=200;
const c=document.getElementById('c'), ctx=c.getContext('2d');
const img=ctx.createImageData(W,H);
const hud=document.getElementById('hud');
const KEY={ArrowLeft:0xAC,ArrowRight:0xAE,ArrowUp:0xAD,ArrowDown:0xAF,
ControlLeft:0xA3,ControlRight:0xA3,Space:0xA2,ShiftLeft:0xB6,ShiftRight:0xB6,
Enter:13,Escape:27,Tab:9,KeyA:0xA0,KeyD:0xA1,Comma:0x2C,Period:0x2E,
KeyY:121,KeyN:110,Backspace:0x7F};
for(let i=1;i<=7;i++) KEY['Digit'+i]=48+i;
function sendKey(code,down){
  if(!(code in KEY)) return;
  fetch('/key?c='+encodeURIComponent(code)+'&d='+(down?1:0),{method:'POST',cache:'no-store'}).catch(()=>{});
}
window.addEventListener('keydown',e=>{ if(e.code in KEY){ e.preventDefault(); if(!e.repeat) sendKey(e.code,1);} });
window.addEventListener('keyup',e=>{ if(e.code in KEY){ e.preventDefault(); sendKey(e.code,0);} });
window.addEventListener('blur',()=>{ for(const k of Object.keys(KEY)) sendKey(k,0); });
const baseHud='Setas: andar/girar · A/D: strafe · Ctrl: atirar · Espaço: usar · Shift: correr · 1-7: armas · Tab: mapa · Esc: menu';
let frames=0, last=performance.now(), fps=0, errs=0;
async function loop(){
  try{
    const r=await fetch('/frame',{cache:'no-store'});
    const ab=await r.arrayBuffer();
    if(ab.byteLength===64768){
      const u8=new Uint8Array(ab);
      const p=u8.subarray(64000,64768);
      const d=img.data;
      for(let i=0,j=0;i<64000;i++,j+=4){
        const o=u8[i]*3;
        d[j]=p[o]; d[j+1]=p[o+1]; d[j+2]=p[o+2]; d[j+3]=255;
      }
      ctx.putImageData(img,0,0);
      frames++;
      const now=performance.now();
      if(now-last>=1000){ fps=frames*1000/(now-last); frames=0; last=now; hud.textContent=baseHud+' — '+fps.toFixed(0)+' fps'; }
    }
  }catch(e){ errs++; }
  setTimeout(loop, 15);
}
c.addEventListener('click',()=>c.focus());
window.addEventListener('load',()=>{ c.focus(); loop(); });
</script></body></html>
""".encode("utf-8")

MM = None


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(PAGE)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(PAGE)
        elif u.path == "/frame":
            data = bytes(MM[0:FB_TOTAL])
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_error(404)

    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/key":
            q = parse_qs(u.query)
            code = q.get("c", [""])[0]
            down = q.get("d", ["0"])[0] == "1"
            k = KEY.get(code)
            if k is not None:
                try:
                    fd = os.open("/tmp/doom_in", os.O_WRONLY | os.O_NONBLOCK)
                    os.write(fd, bytes([1 if down else 0, k & 0xFF]))
                    os.close(fd)
                except OSError:
                    pass
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_error(404)


def main():
    global MM
    fb = "/tmp/doom_fb"
    for _ in range(100):
        if os.path.exists(fb) and os.path.getsize(fb) >= FB_TOTAL:
            break
        time.sleep(0.1)
    while True:
        try:
            f = open(fb, "r+b")
            if os.fstat(f.fileno()).st_size < FB_TOTAL:
                f.truncate(FB_TOTAL)
            MM = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
            break
        except OSError:
            time.sleep(0.2)
    srv = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    print("Doom web em http://0.0.0.0:%d" % PORT, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
