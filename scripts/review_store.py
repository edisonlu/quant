"""Admin settings shared by web and D5. Master key stays outside the repository."""
from pathlib import Path
import json
import os
import re
import secrets
import threading
import time
import requests
from cryptography.fernet import Fernet, InvalidToken

from scripts import review_models as models

MASTER = Path.home()/".config"/"quant-lab"/"review.key"
LOCK = threading.Lock()


def cipher(create=False):
    if create and not MASTER.exists():
        MASTER.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        with os.fdopen(os.open(MASTER,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"wb") as f:
            f.write(Fernet.generate_key())
    return Fernet(MASTER.read_bytes())


def read():
    try:
        data = json.loads(models.CONFIG.read_text(encoding="utf8"))
    except FileNotFoundError:
        data = {"provider":models.selection()}
    if not isinstance(data,dict) or data.get("provider") not in (*models.PROVIDERS,"off"):
        raise ValueError("invalid config")
    return data


def summary(data):
    profiles = {}
    for name,(var,default,_) in models.PROVIDERS.items():
        p = data.get("profiles",{}).get(name,{})
        profiles[name] = dict(model=p.get("model",os.getenv("D5_"+name.upper()+"_MODEL",default)),
                              mask=p.get("mask",""),source="saved" if p.get("token") else
                              "environment" if os.getenv(var) else "none")
        if name=="qwen":
            profiles[name].update(workspace=p.get("workspace",os.getenv("D5_QWEN_WORKSPACE","")),
                                  region=p.get("region",os.getenv("D5_QWEN_REGION","ap-southeast-1")))
    return dict(provider=data["provider"],enabled=data.get("enabled",os.getenv("D5_ENABLE_AI")=="1")
                and data["provider"]!="off",profiles=profiles,revision=data.get("revision",""))


def resolve(data,name):
    p = data.get("profiles",{}).get(name,{})
    spec = models.endpoint(name,p)
    if p.get("token"):
        try:
            text = cipher().decrypt(p["token"].encode()).decode()
        except InvalidToken:
            raise ValueError("credential unavailable") from None
        if not text.startswith(name+":"):
            raise ValueError("provider mismatch")
        key = text[len(name)+1:]
    else:
        key = os.getenv(spec[0],"").strip()
    return spec,key


def version_table(html):
    """Join by ID in one official table only. Ignore unknown layouts."""
    for table in re.findall(r"<table\b[^>]*>(.*?)</table>",html,re.S|re.I):
        rows = {}
        for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>",table,re.S|re.I):
            row = re.sub(r"<sup\b[^>]*>.*?</sup>","",row,flags=re.S|re.I)
            cells = [re.sub(r"<[^>]+>","",v).strip() for v in
                     re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>",row,re.S|re.I)]
            if cells:
                rows[cells[0]] = cells[1:]
        ids,labels = rows.get("MODEL",[]),rows.get("MODEL VERSION",[])
        if ids and len(ids)==len(labels) and len(set(ids))==len(ids):
            return {k:v for k,v in zip(ids,labels)
                    if re.fullmatch(r"deepseek-[a-z0-9.-]+",k)
                    and re.fullmatch(r"DeepSeek-[a-zA-Z0-9.-]{1,100}",v)}
    return {}


def deepseek_versions():
    # Never share the authenticated catalog request or its headers with docs.
    try:
        r = requests.get("https://api-docs.deepseek.com/quick_start/pricing/",
                         timeout=4,allow_redirects=False)
        return version_table(r.text) if r.status_code==200 else {}
    except requests.RequestException:
        return {}


def catalog(form):
    """Discover model IDs without saving edits or sending inference requests."""
    name = form.provider
    data = read()
    if form.revision != data.get("revision",""):
        raise RuntimeError("stale")
    p = data.setdefault("profiles",{}).setdefault(name,{})
    p.update(model="discovery",workspace=form.workspace,region=form.region)
    if form.key:
        if not re.fullmatch(r"[!-~]{8,512}",form.key):
            raise ValueError("invalid key")
        spec,key = models.endpoint(name,p),form.key
    else:
        spec,key = resolve(data,name)
    if not key:
        raise ValueError("missing key")
    url = spec[2]+"/models"
    headers = {"Authorization":"Bearer "+key}
    params = {}
    if name=="gemini":
        url = "https://generativelanguage.googleapis.com/v1beta/models"
        headers = {"x-goog-api-key":key}
        params = {"pageSize":100}
    elif name=="qwen":
        url = spec[2].removesuffix("/compatible-mode/v1")+"/api/v1/models"
        params = {"page_size":50,"page_no":1}
    found = {}
    deadline = time.monotonic()+20
    partial = True
    for _ in range(20):
        if time.monotonic()>=deadline:
            break
        response = requests.get(url,headers=headers,params=dict(params),timeout=8,allow_redirects=False)
        response.raise_for_status()
        if response.status_code!=200:
            raise ValueError("unexpected response")
        page = response.json()
        if name=="gemini":
            rows = page["models"]
        elif name=="qwen":
            rows = page["output"]["models"]
        else:
            rows = page["data"]
        for row in rows:
            if name=="gemini":
                if "generateContent" not in row.get("supportedGenerationMethods",[]):
                    continue
                mid = row["name"].removeprefix("models/")
                label = row.get("displayName")
            elif name=="qwen":
                mid,label = row["model"],row.get("name")
            else:
                mid,label = row["id"],row.get("display_name") or row.get("name")
            if re.fullmatch(r"[A-Za-z0-9_./:-]{1,120}",mid) and key not in mid:
                found[mid] = (label[:120] if isinstance(label,str) and label and key not in label
                              else found.get(mid,""))
        if name=="gemini" and page.get("nextPageToken"):
            params["pageToken"] = page["nextPageToken"]
        elif (name=="qwen" and rows and
              page["output"].get("page_size",len(rows))*params["page_no"]<page["output"]["total"]):
            params["page_no"] += 1
        else:
            partial = bool(page.get("has_more"))
            break
    verified = []
    if name=="deepseek" and found:
        for mid,label in deepseek_versions().items():
            if mid in found:
                found[mid] = label
                verified.append(mid)
    return dict(models=[dict(id=k,label=found[k]) for k in sorted(found)],partial=partial,
                verified=verified)


def runtime():
    try:
        data = read()
        name = data["provider"]
        if name=="off":
            return name,"off",None,None
        if not data.get("enabled",os.getenv("D5_ENABLE_AI")=="1"):
            return name,"disabled",None,None
        spec,key = resolve(data,name)
        return name,"ready" if key else "missing_key",spec,key
    except (ValueError,OSError,KeyError,TypeError,AttributeError):
        return "off","configuration",None,None


def configure(form, test=False):
    name = form.provider
    with LOCK:
        data = read()
        if form.revision!=data.get("revision",""):
            raise RuntimeError("stale")
        profiles = data.setdefault("profiles",{})
        p = profiles.setdefault(name,{})
        if form.clear and (test or form.key or form.enabled):
            raise ValueError("disable before removal")
        if form.model and not re.fullmatch(r"[A-Za-z0-9_./:-]{1,120}",form.model):
            raise ValueError("invalid model")
        p["model"] = form.model
        if name=="qwen":
            p.update(workspace=form.workspace,region=form.region)
        if form.clear:
            p.pop("token",None)
            p.pop("mask",None)
        if form.key:
            if not re.fullmatch(r"[!-~]{8,512}",form.key):
                raise ValueError("invalid key")
            if not test:
                p["token"] = cipher(create=True).encrypt((name+":"+form.key).encode()).decode()
                p["mask"] = "••••"+form.key[-4:]
        if test or form.enabled:
            if test and form.key:
                spec,key = models.endpoint(name,p),form.key
            else:
                spec,key = resolve(data,name)
            if not key:
                raise ValueError("missing credential")
        if not test:
            if not form.clear or data["provider"]==name:
                data.update(provider=name,enabled=form.enabled)
            data.update(revision=secrets.token_hex(12))
            models.persist(data)
            return summary(data)
    sample = {"symbol":"BTC","asof":"2025-01-01T00:00:00Z","close":100,
              "vote":0.5,"atr_pct":3,"returns_pct":{"1":1,"10":3,"20":4,"60":2,"120":-1}}
    models.judge(sample,key,name,spec)
    return {"ok":True}

