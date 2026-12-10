# Earthquake Data API

API (FastAPI) สำหรับดึงค่าความเร่งจากเซนเซอร์แบบ real-time ของเครือข่าย MU
ผ่าน FDSN (`61.19.55.90`) แยกเป็น 1 แอปต่อ 1 สถานี และบันทึกช่วงที่ค่าเกิน threshold ลง Supabase

## โครงสร้างโฟลเดอร์

```
.
├── README.md
├── supabase_schema.sql          # ตาราง exceedance_events (ใช้ร่วมกันทุกสถานี)
└── stations/
    ├── tmp27_wat_arun/          # วัดอรุณ            TMP27
    ├── tmp26_wat_ratchabophit/  # วัดราชบพิธ          TMP26
    └── tmp31_wat_ratchapradit/  # วัดราชประดิษฐ       TMP31
        ├── c.py                 # ตัวแอป (เหมือนกันทุกสถานี ต่างแค่ STATION / STATION_NAME)
        ├── requirements.txt
        ├── runtime.txt          # python-3.11
        ├── .python-version      # 3.11 (numpy 1.26.4 ไม่รองรับ Python ที่ใหม่กว่า 3.12)
        └── Procfile             # คำสั่ง start: uvicorn c:app --host 0.0.0.0 --port $PORT
```

| สถานี | โฟลเดอร์ | STATION | หน้า realtime |
|---|---|---|---|
| วัดอรุณ | `stations/tmp27_wat_arun` | TMP27 | http://61.19.55.90/realtime/MU/index.php?sc=TMP27 |
| วัดราชบพิธ | `stations/tmp26_wat_ratchabophit` | TMP26 | http://61.19.55.90/realtime/MU/index.php?sc=TMP26 |
| วัดราชประดิษฐ | `stations/tmp31_wat_ratchapradit` | TMP31 | http://61.19.55.90/realtime/MU/index.php?sc=TMP31 |

> TMP31 (วัดราชประดิษฐ) ตอนนี้เซนเซอร์ยังไม่ส่งข้อมูล — แอป deploy ไว้ได้เลย
> ระหว่างนี้ `/data` จะคืนค่า 0 และจะเริ่มมีข้อมูลเองเมื่อเซนเซอร์กลับมา ไม่ต้อง deploy ใหม่

ถ้าแก้โค้ดใน `c.py` ต้องแก้ให้ครบทั้ง 3 โฟลเดอร์

## Endpoints

- `GET /data` — ค่าความเร่ง x/y/z ล่าสุด (500 samples) และช่วงที่เกิน threshold
- `GET /health` — สถานะ, สถานีที่ดึง, FDSN server ที่ใช้อยู่ และสถานะการบันทึก:
  `supabase_status` (`ok` = ต่อได้และตารางมีคอลัมน์ครบ), `pending_exceedances` (รอส่ง/ส่งไม่สำเร็จ),
  `last_saved_at`, `open_exceedance` (กำลังมีเหตุการณ์ที่ยังไม่จบ)

### การบันทึกเหตุการณ์ (exceedance)

- ตรวจทุกตัวอย่างของแกน x (ENE) ตามเวลาจริง ตัวอย่างละครั้งเดียว แม้ข้อมูลแต่ละรอบ (ทุก 5 วินาที) จะซ้อนกัน
- ค่าฐาน (baseline) ของแต่ละแกนคือ **ค่ามัธยฐาน** ของหน้าต่าง 90 วินาที ไม่ใช่ค่าเฉลี่ย
- **กรองค่าผิดปกติจากเครื่องบันทึก:** บางครั้งค่าของช่องหนึ่งไปโผล่ในอีกช่องชั่วขณะ (ห่างจากค่าฐาน ~1 g)
  ตัวอย่างที่แกนใดแกนหนึ่งห่างจากค่าฐานเกิน `MAX_VALID_ACCEL` (ค่าเริ่มต้น 3 m/s²) จะถูกข้ามทั้ง 3 แกน
- เหตุการณ์เริ่มเมื่อ |x| > `EXCEEDANCE_THRESHOLD` และจบเมื่อ |x| ต่ำกว่าเกณฑ์ต่อเนื่อง
  `EVENT_END_HOLD_SECONDS` (ค่าเริ่มต้น 2 วินาที) หรือข้อมูลขาดช่วงเกิน 2 วินาที หรือเจอค่าผิดปกติ —
  แผ่นดินไหวที่สั่นขึ้นลงจึงเป็น **1 แถวต่อ 1 เหตุการณ์** และบันทึกครั้งเดียวตอนจบ
- ถ้าส่ง Supabase ไม่สำเร็จ จะเก็บไว้ในคิวแล้วลองใหม่ทุกรอบ (สูงสุด 1000 เหตุการณ์)
- `start_index` / `end_index` / `peak_index` คือลำดับตัวอย่างนับจากจุดเริ่มเหตุการณ์ (เริ่มที่ 0)
- ค่าความเร่งที่บันทึกเป็นหน่วย m/s² (คอลัมน์ชื่อ `*_mg` แต่ค่าไม่ใช่ mg) เกณฑ์ 0.02 m/s² ≈ 2.04 mg

## Environment variables

| ตัวแปร | ค่าเริ่มต้น | หมายเหตุ |
|---|---|---|
| `SUPABASE_URL` | – | **ต้องตั้ง** ถ้าจะบันทึกลง Supabase |
| `SUPABASE_SERVICE_ROLE_KEY` | – | **ต้องตั้ง** ถ้าจะบันทึกลง Supabase (เป็นความลับ ห้าม commit) |
| `SAVE_EXCEEDANCES` | `true` | ตั้ง `false` ถ้าไม่ต้องการบันทึก |
| `SUPABASE_TABLE` | `exceedance_events` | |
| `STATION` / `STATION_NAME` | ตามโฟลเดอร์ | ไม่ต้องตั้ง เว้นแต่จะเปลี่ยนสถานี |
| `NETWORK` | `MU` | |
| `FDSN_SERVER` | `http://61.19.55.90:8787` | ถ้าต่อไม่ได้จะลอง `:8788` และ `:80` ต่อเอง |
| `EXCEEDANCE_THRESHOLD` | `0.02` | m/s² |
| `MAX_VALID_ACCEL` | `3.0` | m/s² — เกินนี้ถือเป็นค่าผิดปกติของเครื่อง |
| `EVENT_END_HOLD_SECONDS` | `2.0` | ต้องต่ำกว่าเกณฑ์นานเท่านี้จึงถือว่าเหตุการณ์จบ |
| `FETCH_WINDOW` / `CACHE_INTERVAL` / `NUM_SAMPLES` | `90` / `5` / `500` | วินาที / วินาที / จำนวน sample |
| `API_VALUE_DIVISOR` | `26164` | |

## Deploy บน Railway

ทั้ง 3 สถานีอยู่ใน Railway project `renewed-stillness` (environment `production`)
แยกเป็น 1 service ต่อ 1 สถานี ทุก service ต่อกับ GitHub repo `zeptek-technologies/earthquake` branch `main`

> Railway เลิกรองรับ Config-as-code (`railway.json`) แล้ว service ใหม่เปิดใช้ไม่ได้
> repo นี้จึงไม่มี `railway.json` ให้ตั้งค่าในหน้า **Settings** ของแต่ละ service ตามด้านล่างแทน

| service | Root Directory | Watch Paths |
|---|---|---|
| `earthquake_wat_arun` | `/stations/tmp27_wat_arun` | `/stations/tmp27_wat_arun/**` |
| `earthquake_wat_ratchabophit` | `/stations/tmp26_wat_ratchabophit` | `/stations/tmp26_wat_ratchabophit/**` |
| `earthquake_wat_ratchapradit` | `/stations/tmp31_wat_ratchapradit` | `/stations/tmp31_wat_ratchapradit/**` |

ค่าที่เหมือนกันทุก service (Settings):

คำสั่ง start มาจาก `Procfile` ในแต่ละโฟลเดอร์ ไม่ต้องตั้งเอง

| หัวข้อ | ค่า |
|---|---|
| Healthcheck Path | `/health` |
| Healthcheck Timeout | `300` |
| Restart Policy | On Failure, retries `10` |

### Variables

`earthquake_wat_arun` เก็บค่า Supabase และค่าตั้งต้นไว้ service อื่นอ้างค่าจากตัวนี้ด้วย reference
(ไม่ต้อง copy key ไปหลายที่) — ใส่ผ่าน **Variables → Raw Editor**:

```
CACHE_INTERVAL=${{earthquake_wat_arun.CACHE_INTERVAL}}
FETCH_WINDOW=${{earthquake_wat_arun.FETCH_WINDOW}}
NETWORK=${{earthquake_wat_arun.NETWORK}}
NUM_SAMPLES=${{earthquake_wat_arun.NUM_SAMPLES}}
SAVE_EXCEEDANCES=${{earthquake_wat_arun.SAVE_EXCEEDANCES}}
SUPABASE_URL=${{earthquake_wat_arun.SUPABASE_URL}}
SUPABASE_SERVICE_ROLE_KEY=${{earthquake_wat_arun.SUPABASE_SERVICE_ROLE_KEY}}
SUPABASE_TABLE=${{earthquake_wat_arun.SUPABASE_TABLE}}
```

**ห้าม** อ้าง `STATION` จาก `earthquake_wat_arun` — แต่ละโฟลเดอร์มีค่า STATION ของตัวเองอยู่แล้ว

### เพิ่มสถานีใหม่

1. copy โฟลเดอร์สถานีที่มีอยู่ แก้ `STATION` / `STATION_NAME` ใน `c.py` แล้ว push
2. Railway project → **+ Add → GitHub Repository** → `zeptek-technologies/earthquake`
3. ตั้งชื่อ service, Root Directory, Watch Paths และค่าในตารางด้านบน
4. ใส่ Variables ตามด้านบน → **Settings → Networking → Generate Domain**
5. เปิด `https://<domain>/health` ต้องเห็น `station` ถูกต้อง และ `supabase_configured: true`

### Supabase

ตาราง `exceedance_events` สร้างจาก `supabase_schema.sql` (รันใน SQL Editor ครั้งเดียว)
ทุกสถานีบันทึกลงตารางเดียวกัน แยกกันด้วยคอลัมน์ `station`

## รันบนเครื่อง

```bash
cd stations/tmp26_wat_ratchabophit
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
SAVE_EXCEEDANCES=false uvicorn c:app --port 8000
```

แล้วเปิด http://localhost:8000/health และ http://localhost:8000/data
