import json,re,os
from pathlib import Path
body=os.environ["ISSUE_BODY"]
repo=Path("config/resorts.json")
def field(label):
 m=re.search(r"### "+re.escape(label)+r"\s*\n+(.+?)(?=\n### |\Z)",body,re.S)
 return m.group(1).strip() if m else ""
name=field("雪場名稱"); area=field("地區"); lat=field("緯度"); lon=field("經度"); elev=field("代表海拔（公尺）"); rid=field("英文識別碼（選填）")
if not all([name,area,lat,lon,elev]): raise SystemExit("Required issue fields are missing")
lat=float(lat); lon=float(lon); elev=int(float(elev))
if not (-90<=lat<=90 and -180<=lon<=180 and 0<=elev<=9000): raise SystemExit("Coordinates or elevation out of range")
if not rid:
 rid=re.sub(r"[^a-z0-9]+","_",name.lower()).strip("_")
if not rid or not re.fullmatch(r"[a-z0-9_]{2,48}",rid): raise SystemExit("Invalid resort ID")
items=json.loads(repo.read_text(encoding="utf-8"))
if any(x["id"]==rid for x in items): raise SystemExit("This resort ID already exists")
items.append({"id":rid,"name":name,"area":area,"lat":lat,"lon":lon,"elevation_m":elev,"jma_station_id":None,"jma_station_status":"pending_verification"})
repo.write_text(json.dumps(items,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
print(f"Added {name} ({rid})")
