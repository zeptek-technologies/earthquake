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
        └── railway.json         # คำสั่ง start, healthcheck, watch path ของสถานีนั้น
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
- `GET /health` — สถานะ, สถานีที่ดึง, FDSN server ที่ใช้อยู่, ตั้งค่า Supabase แล้วหรือยัง
- `GET /docs` — หน้าเอกสาร API อัตโนมัติ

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
| `EXCEEDANCE_THRESHOLD` | `0.02` | |
| `FETCH_WINDOW` / `CACHE_INTERVAL` / `NUM_SAMPLES` | `90` / `5` / `500` | วินาที / วินาที / จำนวน sample |
| `API_VALUE_DIVISOR` | `26164` | |

## Deploy บน Railway

แต่ละสถานีเป็น 1 service ใน Railway ทั้ง 3 service ใช้ GitHub repo เดียวกัน ต่างกันที่ Root Directory

### 1. เตรียม Supabase (ทำครั้งเดียว)

เปิด Supabase → **SQL Editor** → วางเนื้อหา `supabase_schema.sql` แล้วกด Run
ทุกสถานีบันทึกลงตารางเดียวกัน แยกกันด้วยคอลัมน์ `station`

### 2. Push โค้ดขึ้น GitHub

### 3. สร้าง service ต่อสถานี

ทำซ้ำข้อนี้กับทุกสถานี (ตัวอย่างใช้วัดราชบพิธ):

1. ใน Railway project กด **+ Create → GitHub Repo** → เลือก `zeptek-technologies/earthquake`
2. เข้า service → **Settings**
   - **Source → Root Directory:** `/stations/tmp26_wat_ratchabophit`
   - **Config-as-code → Railway Config File:** `/stations/tmp26_wat_ratchabophit/railway.json`
     (ต้องใส่ path เต็มจาก root ของ repo — Railway ไม่หาไฟล์นี้ใน Root Directory ให้เอง)
   - ตั้งชื่อ service ให้จำง่าย เช่น `tmp26-wat-ratchabophit`
3. **Variables:** ใส่ `SUPABASE_URL` และ `SUPABASE_SERVICE_ROLE_KEY`
   (แนะนำให้ตั้งเป็น **Shared Variables** ที่ Project Settings ครั้งเดียว แล้วอ้างใน service ด้วย
   `${{shared.SUPABASE_URL}}` และ `${{shared.SUPABASE_SERVICE_ROLE_KEY}}`)
4. **Settings → Networking → Generate Domain** เพื่อให้ได้ URL สาธารณะ
5. กด **Deploy** แล้วเปิด `https://<domain>/health` ต้องเห็น `"station": "TMP26"`
   และ `"supabase_configured": true`

| service | Root Directory | Railway Config File |
|---|---|---|
| วัดอรุณ | `/stations/tmp27_wat_arun` | `/stations/tmp27_wat_arun/railway.json` |
| วัดราชบพิธ | `/stations/tmp26_wat_ratchabophit` | `/stations/tmp26_wat_ratchabophit/railway.json` |
| วัดราชประดิษฐ | `/stations/tmp31_wat_ratchapradit` | `/stations/tmp31_wat_ratchapradit/railway.json` |

`railway.json` ของแต่ละสถานีตั้ง watch path ไว้ เมื่อ push จะ deploy ใหม่เฉพาะสถานีที่มีไฟล์เปลี่ยน

### ถ้ามี service วัดอรุณที่ deploy จาก root ของ repo อยู่แล้ว

ไฟล์ของวัดอรุณย้ายไปอยู่ที่ `stations/tmp27_wat_arun/` แล้ว ให้แก้ service เดิม
**Root Directory** และ **Railway Config File** ตามตารางด้านบน ก่อนหรือทันทีหลัง push
ไม่อย่างนั้น build ใหม่จะหา `c.py` ไม่เจอ (ระหว่างนั้น Railway ยังรันเวอร์ชันเดิมไว้ให้)
URL และ Variables เดิมใช้ต่อได้

## รันบนเครื่อง

```bash
cd stations/tmp26_wat_ratchabophit
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
SAVE_EXCEEDANCES=false uvicorn c:app --port 8000
```

แล้วเปิด http://localhost:8000/health และ http://localhost:8000/data
