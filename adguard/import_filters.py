import os, json, time, sys, urllib.request, urllib.error, http.cookiejar

BASE = os.environ.get("AGH_URL", "http://127.0.0.1:3000")
USER = os.environ.get("AGH_USER", "admin")
PASS = os.environ["AGH_PASS"]

cj = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

def req(path, data=None, timeout=180):
    body = None if data is None else json.dumps(data).encode()
    r = urllib.request.Request(BASE + path, data=body,
        headers={"Content-Type": "application/json"},
        method="POST" if data is not None else "GET")
    try:
        with op.open(r, timeout=timeout) as f:
            return f.status, f.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return None, repr(e).encode()

st, b = req("/control/login", {"name": USER, "password": PASS}, timeout=20)
if st != 200:
    print("LOGIN FALHOU", st, b[:200]); sys.exit(1)

items = json.load(open("/tmp/ListasAdguard.json"))["filters"]
print("itens no JSON:", len(items), "esperado enabled=true:", sum(1 for x in items if x["enabled"]), "false:", sum(1 for x in items if not x["enabled"]), flush=True)

def status_filters():
    st, b = req("/control/filtering/status", timeout=30)
    if st != 200:
        return None, None
    d = json.loads(b)
    fl = {f["url"].strip(): f for f in (d.get("filters") or [])}
    return fl, d

added = 0
already = 0
updated = 0
errors = []
for idx, it in enumerate(items, 1):
    name = it["name"]; url = it["url"].strip(); enabled = bool(it["enabled"])
    fl, _ = status_filters()
    if fl is None:
        errors.append((name, "status failed")); continue
    cur = fl.get(url)
    if cur is None:
        st, b = req("/control/filtering/add_url", {"name": name, "url": url, "whitelist": False}, timeout=300)
        if st not in (200, 201):
            msg = b[:160].decode(errors="replace")
            print("[%d/42] ADD FAIL %s HTTP=%s %s" % (idx, name, st, msg), flush=True)
            errors.append((name, "add", st, msg)); continue
        added += 1
        cur = None
        for _ in range(40):
            fl, _ = status_filters()
            cur = (fl or {}).get(url)
            if cur:
                break
            time.sleep(0.5)
        if not cur:
            errors.append((name, "not found after add"))
            print("[%d/42] ADD OK MAS NAO ACHOU %s" % (idx, name), flush=True); continue
    else:
        already += 1

    ok = False; st = None; last = None
    for attempt in range(4):
        st, b = req("/control/filtering/set_url", {
            "url": cur["url"], "whitelist": False,
            "data": {"name": name, "url": cur["url"], "enabled": enabled}
        }, timeout=90)
        time.sleep(0.4)
        fl, _ = status_filters()
        cur2 = (fl or {}).get(url)
        last = cur2
        ok = (st in (200, 201) and cur2 is not None and cur2.get("name") == name and bool(cur2.get("enabled")) == enabled)
        if ok:
            break
    if ok:
        updated += 1
        print("[%d/42] OK %-48s enabled=%-5s rules=%s" % (idx, name, enabled, last.get("rules_count")), flush=True)
    else:
        msg = b[:160].decode(errors="replace") if b else ""
        errors.append((name, "set_url/verify", st, msg, last and (last.get("name"), last.get("enabled"))))
        print("[%d/42] FAIL %s st=%s state=%s %s" % (idx, name, st, last and (last.get("name"), last.get("enabled")), msg), flush=True)

# validacao final
fl, d = status_filters()
missing = []; mismatch = []
for it in items:
    url = it["url"].strip(); name = it["name"]; en = bool(it["enabled"])
    f = (fl or {}).get(url)
    if not f: missing.append(name); continue
    if f.get("name") != name or bool(f.get("enabled")) != en:
        mismatch.append((name, f.get("name"), en, f.get("enabled")))
print("RESUMO: adicionados=%d ja_existiam=%d atualizados_ok=%d erros=%d" % (added, already, updated, len(errors)))
print("VALIDACAO: total_filtros=%d presentes_42=%d faltando=%d mismatch=%d" % (len(fl or {}), 42 - len(missing), len(missing), len(mismatch)))
present = [it for it in items if it["url"].strip() in (fl or {})]
dis_expected = [it["name"] for it in items if not it["enabled"]]
dis_actual = [it["name"] for it in present if not fl[it["url"].strip()].get("enabled")]
en_actual = [it["name"] for it in present if fl[it["url"].strip()].get("enabled")]
print("ativos_entre_42=%d desativados_entre_42=%d" % (len(en_actual), len(dis_actual)))
print("desativados atuais:", sorted(dis_actual))
print("desativados esperados:", sorted(dis_expected))
zero_rules = [(f.get("name"), f.get("id")) for it in present if it["enabled"] for f in [fl[it["url"].strip()]] if not f.get("rules_count")]
print("ativos com rules_count=0 (podem estar baixando ou falharam):", zero_rules)
for m in missing: print("FALTANDO:", m)
for m in mismatch: print("MISMATCH:", m)
for e in errors: print("ERRO:", e)
