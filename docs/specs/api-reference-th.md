# Atlas API Reference

[English](api-reference-en.md) · **ภาษาไทย** · [OpenAPI 3.1](openapi.yaml)

สถานะ: **Current API specification v1.3**<br>
อ้างอิงระบบ: `atlas/app.py` ณ วันที่ 2026-07-01<br>
Base URL ปริยาย: `http://127.0.0.1:8787`

เอกสารนี้อธิบาย HTTP API ที่มีอยู่จริงใน Atlas ปัจจุบัน ส่วน contract ของ workflow graph
และ trigger แบบ machine-readable อยู่ใน:

- [Workflow Definition JSON Schema](workflow-definition.schema.json)
- [Workflow Trigger JSON Schema](workflow-trigger.schema.json)
- [Visual Workflow Builder Specification](workflow-visual-builder-spec-th.md)

## 1. เริ่มใช้งาน

```bash
BASE_URL=http://127.0.0.1:8787
curl -sS "$BASE_URL/api/health"
```

ผลลัพธ์:

```json
{"ok":true,"service":"atlas-control-plane","db":"/path/data/atlas.sqlite","workers":2}
```

API ยังไม่มี prefix แบบ `/v1`; client ควร pin กับ commit/release ที่ใช้งาน และติดตาม
เอกสารนี้เมื่อ contract เปลี่ยน

## 2. Authentication, CORS และความปลอดภัย

Atlas กำหนดให้ใช้ API token รายผู้ใช้เป็นค่าเริ่มต้น สร้าง administrator คนแรกด้วย:

```bash
python3 -m atlas.admin create-admin admin
```

ส่ง token ด้วย header:

```bash
curl -H 'Authorization: Bearer <token>' "$BASE_URL/api/workers"
```

หรือ query parameter:

```text
GET /api/jobs/{job_id}/events?token=<token>
```

Atlas ใช้ prefix `Bearer ` แบบแยกตัวพิมพ์เล็กและใหญ่ ระบบตรวจ credential ที่เลือกเทียบกับ
`ATLAS_API_TOKEN` ก่อน หากตรงกันจะใช้ identity `legacy` ซึ่งมีสิทธิ์ admin และไม่มี account ID
จากนั้นจึงตรวจ token รายบัญชีและใช้ role ปัจจุบันของบัญชีที่ active เมื่อยืนยันตัวตนสำเร็จ
bearer ของ viewer ที่ถูกต้องยังคงได้รับ 403 เมื่อเรียกการเขียนข้อมูล

เมื่อ bypass ไม่มีผล ระบบให้ bearer ที่ไม่ว่างใน header มาก่อน หากไม่มี bearer ดังกล่าว
Atlas จะใช้ค่า query `token` ตัวแรกที่ parse ได้ เฉพาะคำขอ GET ที่ path ลงท้ายด้วย `/events`
หาก bearer ที่ไม่ว่างยืนยันตัวตนไม่ผ่าน ระบบจะไม่ใช้ query token แทน
ตัวเลือกนี้รองรับ `EventSource` ของ browser ควรใช้ header เมื่อทำได้ เนื่องจาก URL อาจถูกบันทึกใน log

**N1.** ค่าเริ่มต้นของ `ATLAS_LOOPBACK_NO_AUTH` คือ `false` เมื่อเปิดสำหรับ development
จะมีผลเฉพาะ socket peer `127.0.0.1` และ `::1` คำขอที่ไม่มี `Authorization` ใช้
identity `local` ซึ่งมีสิทธิ์ admin และไม่มี account ID โดยข้าม query token แม้จะส่งมาด้วย
หากส่ง header ต้องยืนยันตัวตนให้สำเร็จ header ที่ว่าง ใช้ scheme อื่น ผิดรูปแบบ หรือส่งซ้ำ
ได้รับ HTTP 401 แม้หนึ่งใน header ที่ส่งซ้ำจะมี bearer ที่ถูกต้อง ตัวอย่าง token ที่ได้รับ 401
ได้แก่ token ที่ไม่รู้จัก หมดอายุ ถูก revoke หรือเป็นของบัญชีที่ถูกปิดใช้งานหรือถูกลบ
ระบบจะไม่ใช้ query token แทนเมื่อ header ยืนยันตัวตนไม่ผ่าน และจะไม่ใช้ `local` แทนเมื่อ
RBAC ปฏิเสธคำขอ การจัดการ header ที่ส่งซ้ำนอกเงื่อนไข bypass คงพฤติกรรมเดิม

**D2.** Credential ที่เปรียบเทียบไม่ได้ เช่น bearer ที่มีอักขระนอก ASCII หรือ query token
ของ event stream ที่ถูกเลือกและมีอักขระดังกล่าว ได้รับ HTTP 401 เดียวกันในทุกโหมดของ bypass
ข้อผิดพลาดการยืนยันตัวตนมี Content-Type `application/json` และ body
`{"error":"unauthorized"}` สำหรับ `HEAD` ระบบส่งเฉพาะ headers

bypass ให้สิทธิ์ admin แก่คำขอที่ไม่มี header รวมถึงคำขอจากหน้าเว็บเมื่อไม่ได้กำหนด CORS
allowlist โดย `local` สามารถสร้างบัญชี admin จริงเพื่อใช้ตัดสิน restricted approval ตามกฎ
การตัดสินตามปกติ ให้ปิด bypass ใน deployment ที่ใช้ร่วมกันและใน production รวมถึงเมื่อ
วางหลัง proxy หรือ BFF บนเครื่องเดียวกัน การรับประกันความปลอดภัยของ restricted gate
อยู่ภายใต้เงื่อนไขว่าปิด bypass

ข้อจำกัดปัจจุบัน:

- ไม่มี TLS ในตัว ควรวางหลัง HTTPS reverse proxy เมื่อใช้ข้ามเครื่อง
- เมื่อไม่ได้กำหนด allowlist `ATLAS_CORS_ORIGINS` ค่า CORS คือ
  `Access-Control-Allow-Origin: *` โดยอนุญาต headers `authorization`,
  `content-type` และ `x-filename`
- worker token ถูกเข้ารหัสแบบ authenticated ciphertext เมื่อกำหนด
  `ATLAS_SECRET_KEY`; หากไม่กำหนด Atlas จะเตือนและคง plaintext compatibility
  โดย API ไม่ส่งค่ากลับ มีเพียง `token_set`

Identity endpoints:

- `POST /api/auth/login` รับ `username` และ `password` แล้วคืน **dashboard session** แบบ raw
  เพียงครั้งเดียว พร้อม public user metadata และ `session.expires_at` โดย session หมดอายุ
  ปริยายใน 8 ชั่วโมง และจำกัด session ที่ใช้งานพร้อมกันต่อผู้ใช้ไว้ 5 รายการ; เมื่อเกินจะ
  revoke เฉพาะ session ที่เก่าที่สุด `GET /api/me` คืน metadata ของ session ซ้ำเพื่อให้ UI
  เตือนก่อนหมดอายุได้
- การตรวจ bearer รายบัญชีอัปเดต `last_used_at` แม้เรียกผ่าน loopback หรือถูก RBAC ปฏิเสธ
  ในขั้นถัดไป `POST /api/auth/logout` revoke token ที่ใช้ยืนยันตัวตนและบันทึก audit ของบัญชี
  การตรวจพบครั้งแรกว่า token ของบัญชี active หมดอายุและยังไม่ถูก revoke จะ revoke token
  และบันทึก expiry audit ส่วน `local` ที่เข้าโดยไม่มี header ไม่มี session metadata
- การล็อกอินที่ล้มเหลวถูกจำกัดในหน่วยความจำด้วย normalized username + direct peer IP ก่อน
  ตรวจรหัสผ่าน (ปริยาย 5 ครั้ง/นาที แล้ว cooldown 60 วินาที) เมื่อถูกจำกัดจะได้ `429` พร้อม
  `Retry-After`; Atlas ไม่เชื่อ `X-Forwarded-For` โดยเจตนา การ restart process จะล้างหน้าต่าง
  ป้องกันระยะสั้นนี้ ดังนั้น reverse proxy ใน production ต้องจำกัด rate ที่ public edge ด้วย
- API token ที่ admin ออกให้มี `purpose: "api"` ซึ่งแก้ไม่ได้; ส่ง `expires_at` UTC ในอนาคต
  แบบ optional ไปที่ `POST /api/tokens` หรือไม่ส่งเพื่อให้ integration token ไม่หมดอายุอย่างชัดเจน
  metadata ของ token แสดง `purpose`, `expires_at`, `revoked_at` แต่ไม่แสดง raw token หรือ hash
- CRUD สำหรับ admin เท่านั้น: `/api/users`, `/api/users/{id}`, `/api/tokens` และ
  `/api/tokens/{id}` พร้อม alias `POST /api/tokens/{id}/revoke`
- `viewer` อ่านทรัพยากรทั่วไปได้ `operator` รัน job และ workflow และตัดสิน approval ได้
  `auditor` อ่าน audit, usage และ delivery เพิ่มเติม ส่วน `admin` มีสิทธิ์ทั้งหมด
  `approver` มีเฉพาะ `read` และ `approvals.decide` ซึ่งรวมการอ่านทรัพยากรทั่วไปทั้ง
  instance การดาวน์โหลด การเรียก `/api/me` และ logout สร้างบัญชีได้ด้วย
  `python3 -m atlas.admin create-user USERNAME --role approver`

## 3. รูปแบบ request/response

### JSON

- JSON request body ต้องเป็น object ไม่รับ array เป็น root
- ใช้ `Content-Type: application/json`
- action ที่ไม่มี payload อาจส่ง body ว่างหรือ `{}`
- เวลาใน response เป็น ISO 8601 UTC เช่น `2026-06-29T10:00:00Z`
- ID สร้างโดยระบบพร้อม prefix เช่น `wrk_`, `wsp_`, `job_`, `wfd_`, `wfr_`,
  `art_`, `apr_`, `wtr_`, `usg_`

### Errors

Error ทุกประเภทเป็น JSON รูปแบบเดียว:

```json
{"error":"message"}
```

| HTTP | ความหมาย |
| --- | --- |
| `400` | payload, state transition หรือ reference ไม่ถูกต้อง |
| `401` | token ไม่ถูกต้องหรือไม่มี token |
| `403` | role ที่ยืนยันตัวตนแล้วไม่มีสิทธิ์สำหรับ route |
| `429` | ถึง login rate limit; ให้ทำตาม response header `Retry-After` |
| `405` | method ไม่รองรับ; ตรวจ response header `Allow` |
| `404` | resource/route ไม่มี |
| `500` | error ที่ handler ไม่ได้แปลงเป็น validation error |

### Lists และ async operations

- list ส่วนใหญ่ใช้ `?limit=N` ค่าเริ่มต้น 100; ยังไม่มี cursor pagination
- create job/run และบาง approval/trigger action ตอบก่อนงานเบื้องหลังเสร็จด้วย `202`
- ตรวจสถานะต่อด้วย GET, workflow events หรือ job SSE
- API ไม่มี idempotency key ทั่วไป ยกเว้น trigger fire รองรับ `dedupe_key`
- `HEAD` มี status และ header เหมือน `GET` ที่สำเร็จ แต่ไม่มี body; Atlas ไม่มีสัญญา
  partial update สำหรับ `PATCH` จึงตอบ `405` พร้อม `Allow`
- หาก Atlas ปฏิเสธ request ก่อนอ่าน declared request body (เช่น auth/RBAC หรือ method
  ที่ไม่รองรับ) จะปิด HTTP/1.1 connection นั้นแทนการเสี่ยงให้ bytes ของ body ถูกตีความเป็น
  keep-alive request ถัดไป client ควร retry บน connection ใหม่เท่านั้น

## 4. Endpoint catalog

### System, Fleet และ Routing

| Method | Path | ผลลัพธ์ |
| --- | --- | --- |
| GET | `/healthz` | liveness probe ไม่ต้อง auth (`{ok, service, version}`) |
| GET | `/api/health` | สถานะ Atlas (ต้อง auth; รวมจำนวน worker) |
| GET | `/api/workers` | รายการ worker |
| POST | `/api/workers` | create/upsert worker (admin) |
| POST | `/api/workers/poll` | poll worker ทุกตัว |
| GET | `/api/workers/{worker_id}` | worker หนึ่งตัว |
| DELETE | `/api/workers/{worker_id}` | ลบ worker และ workspace ที่ผูก (admin) |
| POST | `/api/workers/{worker_id}/poll` | poll worker หนึ่งตัว |
| POST | `/api/workers/{worker_id}/sync-mode` | ตั้งโหมด sync trust (admin); การเปิด `tunnel`/`forward_auth` จะ probe sync ก่อนบันทึก — ถ้า probe ล้มเหลวคืน 400 และคงโหมดเดิม; บันทึก audit (`worker.sync_mode_changed`) |
| POST | `/api/workers/{worker_id}/gate-required` | ตั้งข้อกำหนดให้ worker ผ่าน gate (admin) และบันทึกการเปลี่ยนแปลงใน audit chain |
| GET | `/api/workspaces` | รายการ workspace |
| POST | `/api/workspaces` | create/upsert workspace |
| GET | `/api/workspaces/{workspace_id}` | workspace หนึ่งตัว |
| DELETE | `/api/workspaces/{workspace_id}` | ลบ workspace |
| GET | `/api/conversations` | 100 conversation ล่าสุด |
| POST | `/api/conversations` | สร้าง conversation |
| POST | `/api/routes/resolve` | preview route โดยไม่สร้าง job |

### Jobs

| Method | Path | ผลลัพธ์ |
| --- | --- | --- |
| GET | `/api/jobs?limit=100` | รายการ job |
| POST | `/api/jobs` | route และเริ่ม job (`202`) |
| GET | `/api/jobs/{job_id}` | job detail |
| POST | `/api/jobs/{job_id}/cancel` | best-effort cancel |
| GET | `/api/jobs/{job_id}/events?after=0` | replay/follow SSE |
| GET | `/api/jobs/{job_id}/artifacts` | Frozen Job Artifacts ของ job (T9a `file_ref` artifacts) |
| POST | `/api/worker-callbacks/{job_id}` | ช่องส่งผลลัพธ์ terminal สำหรับ job แบบ `execution: "callback"` (เฉพาะ worker ใช้ signed callback token ไม่ใช่ user auth) |

### Workflow definitions และ AI builder

| Method | Path | ผลลัพธ์ |
| --- | --- | --- |
| GET | `/api/workflows` | definitions |
| POST | `/api/workflows` | validate และสร้าง definition |
| GET | `/api/workflow-templates` | built-in templates |
| POST | `/api/workflows/draft` | AI draft ที่ validate แล้ว |
| POST | `/api/workflows/{workflow_id}/test-approval-webhook` | ยิง event ทดสอบไปที่ reminder webhook หนึ่งครั้ง |
| POST | `/api/workflows/suggest-workers` | worker suggestions |
| GET | `/api/workflows/{workflow_id}` | definition detail |
| PUT | `/api/workflows/{workflow_id}` | validate และอัปเดต |
| DELETE | `/api/workflows/{workflow_id}` | ลบ definition |
| POST | `/api/workflows/{workflow_id}/validate` | validate preview |
| POST | `/api/workflows/{workflow_id}/explain` | อธิบาย definition |
| POST | `/api/workflows/{workflow_id}/repair` | repair preview ไม่บันทึก |
| POST | `/api/workflows/{workflow_id}/suggest-triggers` | trigger suggestions |

### Solution packs

| Method | Path | หน้าที่ |
|---|---|---|
| GET | `/api/packs` | แสดงรายการ solution pack ที่มีให้ติดตั้ง |
| POST | `/api/packs/import` | validate bundle แล้วสร้าง definition + trigger |
| GET | `/api/packs/{workflow_id}/export` | export definition กลับเป็น bundle |

รูปแบบ bundle: [pack-format.md](pack-format.md). การ import ใช้ตัว validate ของ workflow
graph และ trigger เดิม (ไม่ bypass); bundle ที่ไม่ถูกต้องจะถูกปฏิเสธพร้อม error ที่ชัดเจน
bundle ที่มีลายเซ็นจะถูกตรวจด้วย `ATLAS_SECRET_KEY` ตอน import (pack ที่ถูกแก้ไขจะถูกปฏิเสธ)
ส่วน pack ที่ไม่เซ็นยังนำเข้าได้ `import` ต้องมีสิทธิ์ `workflows.manage`; ส่วนการอ่านต้องมี `read`
การ export และ import จงใจไม่รวม `default_reply`: callback URL ผูกกับ deployment จึงไม่ควรอยู่ใน
bundle ที่ portable — ตั้งค่าใหม่ต่อ instance หลัง import ผ่าน `PUT /api/workflows/{id}`

### Runs, Artifacts และ Approvals

| Method | Path | ผลลัพธ์ |
| --- | --- | --- |
| GET | `/api/workflow-runs` | รายการ runs |
| POST | `/api/workflow-runs` | เริ่ม run (`202`) |
| GET | `/api/workflow-runs/{run_id}` | run + nodes + traversed edges + approvals |
| GET | `/api/workflow-runs/{run_id}/events` | lifecycle events |
| POST | `/api/workflow-runs/{run_id}/pause` | pause |
| POST | `/api/workflow-runs/{run_id}/resume` | resume/recovery retry (`202`) |
| POST | `/api/workflow-runs/{run_id}/cancel` | cancel |
| POST | `/api/workflow-runs/{run_id}/deliver` | ส่งผลลัพธ์ที่เซ็นแล้วไปยัง `_meta.reply.callback_url` ด้วยตนเอง (`202`) |
| GET | `/api/workflow-runs/{run_id}/artifacts` | artifacts ของ run |
| POST | `/api/workflow-runs/{run_id}/files?key=...` | upload binary file artifact |
| GET | `/api/artifacts` | list ข้าม run/job ทั้งหมดแบบ window ใหม่สุดก่อน (`?limit&run_id&job_id&key&kind`; โดยปริยายแถวมี `content`; เพิ่ม `include_content=false` หรือ `view=metadata` เพื่อเอาเฉพาะ metadata; response มี `total`) |
| POST | `/api/artifacts` | สร้าง inline artifact |
| GET | `/api/artifacts/{artifact_id}` | artifact detail |
| GET | `/api/artifacts/{artifact_id}/content` | download `file_ref` |
| GET | `/api/approvals` | approvals พร้อม filter |
| POST | `/api/approvals/{approval_id}/approve` | approve gate (`202`) |
| POST | `/api/approvals/{approval_id}/reject` | reject และ fail run |
| POST | `/api/approvals/{approval_id}/choose` | เลือก branch (`202`) |

### Triggers, Audit และ Usage

| Method | Path | ผลลัพธ์ |
| --- | --- | --- |
| GET | `/api/workflow-triggers` | trigger list |
| POST | `/api/workflow-triggers` | สร้าง trigger |
| GET | `/api/workflow-triggers/{trigger_id}` | trigger detail |
| PUT | `/api/workflow-triggers/{trigger_id}` | update/revalidate |
| DELETE | `/api/workflow-triggers/{trigger_id}` | ลบ trigger/events |
| POST | `/api/workflow-triggers/{trigger_id}/fire` | fire manual/schedule/webhook (`202`) |
| GET | `/api/workflow-triggers/{trigger_id}/events` | trigger event history |
| GET | `/api/audit?limit=100&from=&to=&format=json\|csv` | audit log / export CSV |
| GET | `/api/audit/verify` | ตรวจ audit chain ในฐานข้อมูลและคืนค่า head (admin/auditor) |
| GET | `/api/usage?from=&to=&format=json\|csv` | raw usage ledger (เฉพาะ admin/auditor) |
| GET | `/api/metrics` | ตัวเลขสรุปเชิงปฏิบัติการ (ทุก role ที่ authenticate แล้ว) |

### Deliveries

| Method | Path | ผลลัพธ์ |
| --- | --- | --- |
| GET | `/api/deliveries?run_id=&status=` | รายการ outbound delivery (operator/auditor) |
| POST | `/api/deliveries/{delivery_id}/retry` | ลองส่งใหม่แบบมีขอบเขต 1 ครั้ง (operator, `202`) |

## 5. Workers และ Workspaces

### สร้างหรือแก้ Worker

`POST /api/workers` เป็น upsert จาก `id` หรือ `base_url` เหมือนกับ `DELETE
/api/workers/{worker_id}` route นี้ต้องใช้สิทธิ์ `admin` — token ของ `operator`
จะได้ `403` เฉพาะ `admin` เท่านั้นที่ลงทะเบียนหรือลบ worker ได้:

```bash
curl -sS -X POST "$BASE_URL/api/workers" \
  -H 'content-type: application/json' \
  -d '{
    "name":"Reporter",
    "base_url":"http://127.0.0.1:4317",
    "token":"worker-secret",
    "role":"reporter",
    "tags":["local","news"]
  }'
```

`base_url` เป็น required เว้น `token` ว่างตอน upsert เพื่อเก็บ token เดิม Response ไม่คืน
token จริง:

```json
{"worker":{"id":"wrk_xxx","name":"Reporter","token_set":true,"gate_required":false,"status":"unknown"}}
```

การ Save ผ่าน API ไม่ poll อัตโนมัติ เรียกต่อ:

```bash
curl -sS -X POST "$BASE_URL/api/workers/wrk_xxx/poll"
```

Poll ตอบ 200 แม้ worker offline โดย worker จะมี `status: "offline"` และ `last_error`

### Worker ที่ต้องผ่าน gate

Worker ที่ส่งกลับผ่าน API มี `gate_required` เป็น boolean เสมอ รายการใหม่และรายการเดิม
ที่ผ่าน migration มีค่าเริ่มต้นเป็น `false` ผู้ดูแลที่มีสิทธิ์ admin ตั้งค่าผ่าน
`POST /api/workers/{worker_id}/gate-required` ด้วย body ที่มีเพียง
`{"gate_required":true}` หรือ `{"gate_required":false}` การ upsert และ poll
คงค่าที่กำหนดผ่าน route นี้ เมื่อสำเร็จระบบคืน HTTP 200 `{worker}`
การตรวจการยืนยันตัวตนและสิทธิ์ยังคงคืน HTTP 401/403 ตามเดิม หลังผ่านการตรวจสิทธิ์
Atlas ค้นหา worker ก่อนตรวจ body หากไม่พบ ID ระบบคืน HTTP 404
`{"error":"not found"}` หาก JSON ผิดรูปแบบ ฟิลด์ขาด เกิน หรือซ้ำ หรือค่าไม่ใช่
boolean ระบบคืน HTTP 400 `{"error":"invalid_gate_required"}` การส่งค่าเดิม
ไม่เปลี่ยน timestamp และไม่เพิ่ม audit record

HTTP 403 `{"error":"worker_gate_required","worker_id":"wrk_xxx"}` ระบุ worker
ที่ระบบปฏิเสธ พบได้จาก `POST /api/jobs` ที่ผ่านการตรวจคำขอ เมื่อเป็นปลายทางที่ได้รับเลือกหรือปลายทาง
handoff ที่ทราบแล้ว จาก `POST /api/routes/resolve` เมื่อเป็นปลายทางที่ preview
เลือก และจาก route ต่อไปนี้เมื่อจำเป็นต้องเรียก builder ที่ได้รับเลือก

- `POST /api/workflows/draft`
- `POST /api/workflows/{workflow_id}/suggest-triggers`
- `POST /api/workflows/{workflow_id}/explain`
- `POST /api/workflows/suggest-workers`
- `POST /api/workflows/{workflow_id}/repair`

เมื่อระบบปฏิเสธการเรียก builder คำขอจะสิ้นสุดลง รวมถึงกรณีที่เปิด flag หลัง submit
แต่ก่อนอนุญาตให้ส่งคำขอออก เส้นทางที่ให้ผลภายใน Atlas โดยไม่เรียก builder ยังให้ผลได้ตามเดิม

เมื่อปฏิเสธงานเบื้องหลัง ระบบบันทึก `worker_gate_required` ในฟิลด์ error เดิมของ
workflow node, job หรือ handoff ตามกรณี หาก guard ใน snapshot ผ่านเกณฑ์
แต่ระบบพบ attempt ก่อนหน้าในรอบการเข้า node เดิม จะใช้
`worker_gate_required_recovery_replay` ครอบคลุมการ resume
ตามปกติหลัง attempt ล้มเหลวหรือหมดเวลาขณะที่ run อยู่ในสถานะ paused แม้ Atlas
จะไม่ได้เริ่มระบบใหม่ การเริ่มและ resume run ยังคงใช้ response รูปแบบเดิมของ HTTP 202
และการดำเนินงานที่ถูกขัดจังหวะซ้ำยังต้องได้รับอนุญาตอย่างชัดแจ้ง การปฏิเสธ handoff
ภายหลังไม่เปลี่ยนผลสุดท้ายของ parent job ดู
[Worker ที่ต้องผ่าน gate](../concepts-th.md#17-worker-ที่ต้องผ่าน-gate)

### สร้างหรือแก้ Workspace

```bash
curl -sS -X POST "$BASE_URL/api/workspaces" \
  -H 'content-type: application/json' \
  -d '{
    "worker_id":"wrk_xxx",
    "workspace_key":"atlas",
    "workspace_dir":"/srv/atlas",
    "company":"Example",
    "tags":["backend"]
  }'
```

Required: `worker_id`, `workspace_key`, `workspace_dir` Path ถูกตีความบนเครื่อง worker
ไม่ใช่ Atlas host

## 6. Conversations, Routing และ Jobs

### Conversation

```bash
curl -sS -X POST "$BASE_URL/api/conversations" \
  -H 'content-type: application/json' \
  -d '{"title":"News research","workspace_key":"atlas"}'
```

ถ้าสร้าง job โดยไม่ส่ง `conversation_id`, Atlas สร้าง conversation ใหม่จาก prompt ให้อัตโนมัติ
Conversation เดิมอาจมี session binding ไปยัง thClaws session เดิม

### Preview routing

```bash
curl -sS -X POST "$BASE_URL/api/routes/resolve" \
  -H 'content-type: application/json' \
  -d '{"role":"reporter","workspace_key":"atlas","prompt":"Research AI news"}'
```

ลำดับ route: explicit `workspace_id` → explicit `worker_id` → conversation binding →
auto route จาก online status, workspace key, company, tags, role และ prompt hints

### เริ่ม Job

```bash
curl -sS -X POST "$BASE_URL/api/jobs" \
  -H 'content-type: application/json' \
  -d '{
    "prompt":"Research AI news",
    "role":"reporter",
    "workspace_key":"atlas",
    "model":"optional-model"
  }'
```

ตอบ `202` พร้อม job สถานะ `queued` Job states คือ `queued`, `running`,
`cancel_requested`, `succeeded`, `failed`, `cancelled`

### รันแบบ async (`execution: "callback"`)

งานที่ใช้เวลานานสามารถรันแบบ fire-and-forget ได้ โดยเพิ่ม `execution: "callback"`
ใน request (ค่า default คือ `"stream"` ซึ่งพฤติกรรมเหมือนเดิมทุกไบต์; worker node
และ manager node ใน workflow ก็รับ field `execution` แบบ optional เช่นกัน):

```json
{"prompt": "Summarize this repo", "worker_id": "wrk_reporter", "execution": "callback"}
```

Worker จะตอบ 202 แล้วรันต่อโดยไม่ผูกกับ connection ของ Atlas — job ค้างสถานะ
`running` พร้อม `callback_deadline_at` เมื่อรันเสร็จ worker จะ POST ผลลัพธ์ terminal
มาที่ `POST /api/worker-callbacks/{job_id}` โดยใช้ signed token เฉพาะ dispatch
นั้นที่ Atlas ใส่ไว้ใน callback envelope — **ไม่ใช่** user API token (เป็นข้อยกเว้น
pre-auth จุดเดียวที่มีเอกสารกำกับ ดู `docs/specs/threat-model.md`) Atlas
apply ผลลัพธ์แบบ idempotent: เขียนสถานะ terminal, `summary` → `assistant_text`,
token usage เข้า metering ledger และเก็บ event `callback_result` เชิงโครงสร้าง
(เก็บเฉพาะ**ชื่อ** tool กับตัวนับ — ไม่เก็บ tool input/output เด็ดขาด)
การส่งซ้ำหรือ callback ที่ชนกับ reaper จะลู่เข้าสถานะ terminal เดียว
(ฝั่งที่แพ้ได้ `200` พร้อม `applied: false`) audit บนเส้นทางนี้ใช้ actor
`system:worker-callback`

ข้อกำหนดและขอบเขต:

- ต้องตั้ง `ATLAS_PUBLIC_BASE_URL` (URL ที่ worker เข้าถึง Atlas ได้) และ
  `ATLAS_SECRET_KEY` ไม่งั้น request ถูกปฏิเสธด้วย `400` — การ start workflow run
  ที่ graph มี callback node ก็ถูกปฏิเสธแบบ synchronous เช่นกัน (ไม่มี run ถูกสร้าง)
- job ที่ไม่มี callback กลับมาจะถูก reaper ตัดเป็น failed หลัง
  `ATLAS_CALLBACK_TIMEOUT_SECONDS` (default 3600) โดย callback token ยังใช้ได้
  เลย deadline นานพอครอบ retry ของ worker (3 ครั้งที่ ~0/10/60 วินาที) บวก
  margin กัน clock skew
- body ของ callback ถูกจำกัดขนาด (4 MiB) ก่อนเริ่มอ่าน token ผิดหรือหมดอายุได้
  `401` โดย job ไม่ถูกแตะ (audit เป็น `job.callback_rejected` เฉพาะเมื่อ job id
  มีอยู่จริง และ rate-limit ต่อ job — request ขยะไม่ทำให้เกิดการเขียนถาวรใด ๆ)
  payload ที่ `run_id` หายไปหรือไม่ตรงกับ job id ใน URL เป๊ะ ๆ ถูกปฏิเสธด้วย `400`
- Atlas restart จะไม่ล้ม **job** ที่รอ callback — งานยังรันอยู่บน worker จริง
  ไม่ใช่งานที่ถูกขัดจังหวะ — callback ที่มาช้าหลัง restart ยังปิดงานได้ตามปกติ
  ส่วน **workflow run** ที่ node ของมัน dispatch job แบบ callback ไว้ ยังใช้กติกา
  explicit recovery เดิมหลัง restart: run จะพักที่ `recovery_required` โดย recovery
  entry ติดธง `callback_pending` และผลลัพธ์ terminal ของ job ที่รันอยู่จะมาลงที่
  job row — ให้ตรวจผลนั้นก่อน authorize retry เพราะ retry จะ submit job ใหม่เสมอ

### Frozen Job Artifacts (`collect_files`, T9a)

job (หรือ worker/manager node ใน workflow) สามารถเก็บไฟล์ผลลัพธ์จริงจาก worker
หลังงานเสร็จได้ แทนที่จะส่งต่อเฉพาะข้อความ assistant โดยระบุรายการ path แบบ
relative อย่างชัดเจน:

```json
{"prompt": "เขียนรายงาน", "worker_id": "wrk_reporter", "collect_files": ["reports/out.md", "data/summary.csv"]}
```

Atlas จะส่ง glob เหล่านี้ต่อไปยัง `/agent/run` ของ thClaws (ทั้ง stream และ
`execution:"callback"`) เมื่อ worker สำเร็จแล้วจะอ่าน manifest แบบ frozen จาก
`GET /v1/sessions/{sid}/artifacts?workspace_dir=...` และอ่าน bytes ของสมาชิกผ่าน
`GET /v1/sessions/{sid}/artifacts/{aid}?workspace_dir=...` ตรวจ id/path ที่ไม่ซ้ำหลังทำ
POSIX normalization, relative path ที่ปลอดภัย (รวมถึงปฏิเสธ control character), size ที่ไม่ติดลบ, SHA-256 ตัวพิมพ์เล็ก, เพดาน 256 ไฟล์/
300 MiB รวม และ `skipped[]` ก่อนดาวน์โหลด ทุกไฟล์ต้องมี header `x-sha256`, ความยาว
จริง และ SHA-256 ที่ Atlas คำนวณตรงกับ manifest จึงจะเก็บเป็น `file_ref`:

- **ไม่มี sync fallback** เส้นทางนี้ใช้ Bearer API ของ Job Artifacts เท่านั้น Atlas
  ไม่เรียก `/workspace/sync/export` และไม่อ่าน `sync_mode`; worker รุ่นเก่าหรือ
  ไม่ทำตาม contract จะบันทึก `files.collection_failed` แบบแยกความล้มเหลวและ job ยังสำเร็จ
- **Barrier ก่อน terminal** การเก็บไฟล์จะเสร็จ *ก่อน* เขียนสถานะ `succeeded`
  ดังนั้น handoff และ workflow node ปลายทางจะเห็นชุด artifact ที่นิ่งแล้วเสมอ
  โดย barrier มีเพดานเวลา `ATLAS_COLLECT_DEADLINE_SECONDS` (ค่าเริ่มต้น 120 วินาที)
- **แยกความล้มเหลวและ atomic** manifest ผิดรูป, `skipped[]`, cap, timeout หรือ
  hash/length/header ไม่ตรง จะบันทึก `files.collection_failed` (audit ไม่เก็บเนื้อไฟล์)
  และ job ยังไปถึง `succeeded`; rows และ blobs ถูกเผยแพร่ทั้งหมดหรือไม่เผยแพร่เลย
- manifest ว่างโดยไม่มี `skipped[]` ใช้ได้; ไม่ระบุ `collect_files` จะไม่เรียก Artifact API
  เลย; callback collection อยู่นอก terminal transaction และ lease แบบ durable จะ serialize
  continued session เพื่อกัน snapshot ถูกเขียนทับ
- **เห็นได้ที่ระดับ run** ถ้า job นั้นเป็นของ workflow node ผลลัพธ์เดียวกันจะถูก mirror
  ไปยัง timeline ของ run (`GET /api/workflow-runs/{id}/events`) พร้อม node key:
  `files.collected` พร้อม `{count, requested}` หรือ `files.collection_failed` พร้อม
  `{error, requested}` (error ตัวเดียวกับใน job timeline ที่ redact token แล้ว)
  เก็บเฉพาะจำนวน ไม่มีรายชื่อไฟล์ — กติกาเดียวกับ audit ส่วน job เดี่ยวที่ไม่ใช่ของ
  workflow พฤติกรรมเหมือนเดิมทุกประการ (มีแค่ job timeline กับ audit)

#### Strict collection (`collect_required`)

เนื่องจากการเก็บไฟล์แยกความล้มเหลวออกจากผลของ job ค่าเริ่มต้นคือ node ที่เก็บไฟล์ไม่สำเร็จ
ก็ยังผ่าน และ run ปิดเขียวได้ทั้งที่ไม่มีไฟล์เลย workflow node แบบ worker/manager
เลือกโหมดเข้มได้:

```json
{"id": "analyst", "type": "worker", "collect_files": ["executive_brief.md"], "collect_required": true}
```

- ถ้า job จบแล้วแต่**ไม่มี** `file_ref` artifact ที่คีย์ `files.<node_key>.*` ของ job นั้น
  NODE จะ fail ด้วยข้อความ `declared collect_files produced no artifacts (collection
  failed or matched nothing)` แล้ว run เดินตามกติกา node ล้มเหลวปกติ
  (`stop_on_first_failure`, `failure_summary`)
- ตัว JOB ยังเป็น `succeeded` เสมอ — การเก็บไฟล์ไม่เคยเปลี่ยนผลของ job ความเข้มงวดนี้
  บังคับที่ชั้น workflow ซึ่งอยู่เหนือหลักประกันดังกล่าว
- ต้องเป็น boolean และใส่ได้เฉพาะ node ชนิด `worker`/`manager` ที่ประกาศ `collect_files`
  ด้วย (ไม่เช่นนั้นเป็น validation error ตอน save) เพราะ node ชนิดอื่นไม่เคยรัน job จึงเก็บ
  ไฟล์ไม่ได้ ค่าเริ่มต้น `false` = พฤติกรรมเดิมเป๊ะ

### Handoff

```json
{
  "prompt": "Collect source facts",
  "worker_id": "wrk_reporter",
  "handoff": {
    "enabled": true,
    "worker_id": "wrk_writer",
    "prompt": "Write from this result:\n\n{result}"
  }
}
```

Handoff เริ่มเฉพาะเมื่อ source job สำเร็จและมี assistant text ตัวแปรรองรับคือ
`{result}`, `{source_prompt}`, `{source_job_id}` การ cancel เป็น best effort และ worker
อาจทำ side effect ไปแล้ว

### Job SSE

```bash
curl -N "$BASE_URL/api/jobs/job_xxx/events?after=0"
```

Frame:

```text
id: 4
event: text
data: {"text":"hello","seq":4,"created_at":"..."}
```

Event ที่พบบ่อย: `route`, `session`, `state`, `text`, `error`, `done`,
`cancel_requested`, `handoff_configured`, `handoff_started`, `handoff_skipped`,
`handoff_error`, `message`, `close` นอกจากนี้ Atlas เองยังเติม
`session_lease_waiting`, `session_lease_acquired`, `callback_dispatched` และ
`callback_dispatch_unconfirmed` รอบๆ การจอง session lease และ dispatch ในโหมด
callback ส่วน worker ก็ส่ง structured event เพิ่มเติม — `thinking`,
`user_message_injected`, `usage`, `result` และ event ของ tool/skill คือ
`tool_use_start`, `tool_use_result`, `tool_use_denied`, `skill_invoked`,
`skill_invoked_result` ทั้ง Atlas และ worker อาจส่งชื่อ event อื่นที่ไม่ได้ระบุ
ไว้ที่นี่ได้ — ให้ถือว่าชื่อที่ไม่รู้จักปลอดภัยที่จะข้ามไป

Event ของ tool/skill มีเฉพาะ **structural metadata** เท่านั้น — ไม่เคยมี payload
`input`/`output` ของ tool (ซึ่งอาจมี secret ที่ Atlas ตรวจไม่ได้) โดย `data` ถูก
project เป็น `{id, name, status, input_bytes, output_bytes, input_sha256,
output_sha256}` (ฟิลด์ byte/hash มีเมื่อฝั่งนั้นมีเนื้อหา) ส่วน `status` ปกติเป็น
`started`, `ok`, `error` หรือ `denied` แต่ worker อาจส่งค่าอื่นได้ — ให้ถือเป็น
open string การ project นี้ทำตอน read ด้วย ดังนั้น event ที่ replay จาก database
เก่าก็ไม่เผย raw payload:

```text
id: 7
event: tool_use_result
data: {"id":"t1","name":"Bash","status":"ok","output_bytes":20,"output_sha256":"…","seq":7,"created_at":"…"}
```

ใช้ `after=<last_seq>` เพื่อ resume/replay เมื่อ job terminal และไม่มี event ค้าง server ส่ง
`close` แล้วปิด connection ระหว่าง job ที่ยังทำงานแต่เงียบ Atlas ส่ง SSE comment
`: keepalive` ทุก 15 วินาที และส่ง reconnect hint แรก `retry: 3000`; comment ไม่มี sequence
จึงห้ามเก็บเป็น timeline event

## 7. Workflow Definitions และ AI Builder

### สร้าง definition

```bash
curl -sS -X POST "$BASE_URL/api/workflows" \
  -H 'content-type: application/json' \
  -d '{
    "name":"Research to writer",
    "graph":{
      "start":"researcher",
      "nodes":[
        {"id":"researcher","type":"worker","role":"researcher","prompt":"Research {input.topic}","outputs":["research"]},
        {"id":"writer","type":"worker","role":"writer","prompt":"Write from {artifact.research}"}
      ],
      "edges":[{"from":"researcher","to":"writer","condition":{"type":"always"}}]
    },
    "policy":{"max_jobs":3,"max_iterations":3}
  }'
```

Backend บังคับ `graph`; name/policy มี default แต่ client ควรส่ง canonical payload ตาม
[Workflow Definition Schema](workflow-definition.schema.json) Server ตรวจ graph,
policy, worker/workspace references และ allowlists ก่อนบันทึก

`default_reply` เป็น optional และใช้รูปแบบเดียวกับ `input._meta.reply` เช่น
`{"mode":"webhook","callback_url":"https://relay.internal.nt.th/atlas/reply"}` Atlas
ตรวจ callback กับ `ATLAS_OUTBOUND_ALLOWLIST` ตอนสร้างหรืออัปเดต definition เมื่อ run ใหม่
ไม่มี `input._meta.reply` Atlas จะ copy default นี้ลง input ที่ persist ของ run; reply ระดับ
run มีลำดับสูงกว่า default ที่เก็บไว้จะถูกตรวจกับ allowlist ปัจจุบันอีกครั้ง ณ จังหวะที่ run
inherit มัน — ถ้า allowlist เปลี่ยนจน default ส่งไม่ได้ จะ reject เฉพาะ run ที่จะใช้ default
เท่านั้น ไม่กระทบ run ที่ส่ง reply มาเอง ใช้ `{"mode":"none"}` เป็น default สำหรับ poll หรือส่ง
`null` ใน `PUT` เพื่อล้าง default

`PUT /api/workflows/{id}` เป็น partial update แต่ graph/policy ที่ได้หลัง merge ต้อง valid
ส่ง `"policy": null` เพื่อล้าง policy (อ่านกลับจะเป็น `null` และระบบถือว่าเป็น `{}`)
`DELETE` ลบ definition และ trigger ที่ผูก; run เก่ายังคงอยู่แต่
`workflow_definition_id` อาจเป็น null ตาม foreign-key behavior

### Selector ผู้อนุมัติของ human gate

กำหนด `approvers` บน `human_gate` เพื่อจำกัดผู้มีสิทธิ์ตัดสินเมื่อเข้า gate ครั้งใหม่

```json
{"id":"review","type":"human_gate","approvers":{"users":["reviewer"],"roles":["approver"],"exclude_requester":true}}
```

object รับเฉพาะ `users`, `roles` และ `exclude_requester` ทั้งสอง array ไม่บังคับ
ค่าเริ่มต้นเป็น array ว่างและสมาชิกที่เป็น string ต้องไม่ซ้ำกัน โดยอย่างน้อยหนึ่ง array
ต้องมีสมาชิก ระบบจับคู่ username แบบตรงตัว แยกตัวพิมพ์เล็กและใหญ่ ไม่รับชื่อว่างหรือ
ชื่อที่มี whitespace นำหน้าหรือต่อท้าย role ที่ใช้ได้คือ `admin`, `operator` และ
`approver` ส่วน `exclude_requester` เป็น boolean ค่าเริ่มต้นคือ false หากต้องการ
ใช้ legacy gate ให้ละ `approvers` ทั้ง object

เมื่อ selector ไม่ผ่าน validation ระบบคืน HTTP 400 พร้อม
`{"error":"invalid_gate_approvers","node_key":"review","reason":"invalid_shape"}`
ระบบรายงาน gate แรกที่ไม่ผ่านตามลำดับ `graph.nodes` โดยเลือกเหตุผลแรกที่ตรงตามลำดับต่อไปนี้

1. `invalid_shape` สำหรับ null, ชนิดข้อมูลผิด, property หรือ role ที่ไม่รู้จัก,
   ไม่มีรายการให้เลือก, ค่าซ้ำ หรือ string ที่ไม่ถูกต้อง
2. `role_cannot_decide` เมื่อเป็น role ของ Atlas ที่ไม่มีสิทธิ์ `approvals.decide`
3. `unknown_user` เมื่อไม่พบ username ที่กำหนดให้ต้องมีบัญชี
4. `inactive_user` เมื่อบัญชีที่กำหนดให้ต้อง active ไม่อยู่ในสถานะดังกล่าว
5. `user_cannot_decide` เมื่อบัญชีที่พบไม่มีสิทธิ์ `approvals.decide`

การบันทึกที่ได้สถานะ active การเปิดใช้งาน การเรียก validate โดยตรง และ validation
ของผล AI draft/repair กำหนดให้ต้องพบบัญชีและบัญชีต้อง active การบันทึกทั่วไปที่ได้
สถานะอื่นเก็บชื่อที่ยังไม่พบหรือบัญชี inactive ได้ แต่ยังตรวจสิทธิ์ตัดสินของบัญชีที่พบ
Pack import กำหนดให้ต้องพบทุกบัญชี และบัญชีต้อง active เมื่อ entry เป็น active
หรือไม่ได้ระบุ status การทำ PUT ที่เปลี่ยนเฉพาะสถานะเป็น `draft` หรือ `disabled`
จะข้ามการตรวจ selector และเก็บ graph เดิม การแก้ graph ตรวจตามสถานะที่ได้หลังอัปเดต

### การตรวจปลายทางที่ระบุสำหรับ worker ที่ต้องผ่าน gate

worker node หรือ manager node ที่ระบุปลายทางเป็น worker ที่เปิด flag ไม่ว่าโดยตรง
หรือผ่าน workspace ของ worker นั้น ต้องมี guard ที่ผ่านเกณฑ์ หากไม่ผ่าน ระบบคืน
HTTP 400 พร้อม
`{"error":"workflow_worker_gate_required","worker_id":"wrk_xxx","node_key":"send","reason":"invalid_predecessor"}`
ใช้กับ `POST /api/workflows`, `PUT /api/workflows/{workflow_id}`,
`POST /api/workflows/{workflow_id}/validate`, `POST /api/packs/import`
และผลสุดท้ายของ draft หรือ repair ที่ไม่ผ่านการตรวจ draft อาจใช้โอกาสแก้ไขเดิม
หนึ่งครั้ง ส่วน repair อาจให้ builder ที่ได้รับอนุญาตแก้ graph หาก selector ของ
ผู้อนุมัติผิดรูปแบบ ระบบยังคงใช้ `invalid_gate_approvers`

| `reason` | เงื่อนไข |
| --- | --- |
| `node_is_start` | node ที่ได้รับการป้องกันเป็นจุดเริ่มต้นของ graph |
| `missing_incoming_edges` | node ที่ได้รับการป้องกันไม่มี edge ขาเข้า |
| `invalid_predecessor` | edge ขาเข้าไม่เป็นไปตามกฎของ gate โดยตรงหรือ `all` join เพียงตัวเดียว |
| `guard_join_is_start` | join ที่ทำหน้าที่ guard เป็นจุดเริ่มต้นของ graph |
| `guard_join_missing_incoming_edges` | join ที่ทำหน้าที่ guard ไม่มี edge ขาเข้า |
| `guard_gate_requires_approvers_and_exclusion` | gate ที่ทำหน้าที่ guard ขาด `approvers` ที่ถูกต้องพร้อม `exclude_requester: true` |

หาก graph และ policy ที่มีผลหลัง PUT เหมือนเดิม ระบบจะข้ามการตรวจปลายทางนี้
ยกเว้นกรณีเปลี่ยนสถานะเป็น `active` การละ graph หรือ policy จะใช้ค่าที่บันทึกไว้
ระบบถือว่า policy ที่เป็น null ทั้งชุดเท่ากับ `{}` และไม่พิจารณาลำดับคีย์หรือ whitespace
แต่ยังพิจารณาลำดับสมาชิกใน array และการมีหรือไม่มีคีย์ที่ซ้อนอยู่

### Workflow status คือ execution policy

`status` รับได้เฉพาะ `draft`, `active`, `disabled` (ตอนสร้าง ถ้าไม่ส่งหรือส่ง `null`
จะ default เป็น `draft`; ค่าอื่นทั้งหมดรวมถึง `""`, `false`, `0` ได้ `400`)
และถูกบังคับใช้ที่ทุกทางเริ่ม run — ทั้ง `POST /api/workflow-runs`
โดยตรง, trigger fire และการเริ่มภายในที่อ้าง definition:

| Status | Test run | Production run | Trigger run |
| --- | --- | --- | --- |
| `draft` | ได้ | ถูกบล็อก | ถูกบล็อก |
| `active` | ได้ | ได้ | ได้ |
| `disabled` | ถูกบล็อก | ถูกบล็อก | ถูกบล็อก |

การเปลี่ยน status ถูกบันทึก audit เป็น `workflow_definition.status_change` พร้อมคู่
ค่าเก่า/ใหม่ `status` ของ workflow กับ `enabled` ของ trigger เป็นสวิตช์อิสระต่อกัน:
ปิด trigger จะเงียบเฉพาะ trigger นั้น ส่วน status ที่ไม่ใช่ `active` บล็อก production
run จากทุกทางเข้า แถวที่มีอยู่ก่อนกฎนี้ถูก backfill เป็น `active` (migration 016,
audit เป็น `workflow_definition.status_backfill`) เพื่อไม่ให้ workflow เดิมหยุดทำงาน;
แถวที่ตั้ง `disabled` ไว้อย่างชัดแจ้งจะถูกคงไว้ตามเดิม

response ของการสร้าง, อัปเดต และ validation มี array ระดับบนสุดชื่อ `warnings` เพิ่มเติม
เพื่อความเข้ากันได้ `collect_files` บน node ที่ไม่ใช่ `worker`/`manager` ยังยอมให้ save
graph เดิมได้ แต่จะไม่มีผลตอน runtime; หากต้องการเก็บไฟล์ให้ย้าย field ไปไว้ที่ job node
`POST /api/packs/import` คืน array เดียวกันนี้ด้วย การ import จึงไม่ใช่ทางที่เงียบกว่า
โดยแต่ละบรรทัดขึ้นต้นด้วยชื่อ workflow เพราะหนึ่ง bundle มีได้หลาย workflow
response ของการอ่านก็มีเช่นกัน โดยอยู่ในตัว definition แต่ละอัน (`GET /api/workflows`,
`GET /api/workflows/{id}`) คำนวณตอนอ่านและ write path ไม่สนใจค่านี้ ops console ใช้ตรงนี้
ขึ้นแถบเตือนบน run ของ workflow ที่ตั้งค่าไว้แล้วไม่มีผล

สำหรับ visual editor ให้ส่ง version ที่ client โหลดมาเป็น `expected_version` (และห้ามส่ง
`version` พร้อมกัน) save ที่ version ตรงกันจะเพิ่ม version ของ definition แบบ atomic;
save ที่มีคนแก้แทรกจะได้ `409` เพื่อให้ editor refresh, เสนอทางเลือก merge และไม่เขียนทับ
งานของผู้อื่นแบบเงียบ ๆ

### Input/output interface (v1)

`interface` เป็น optional และ nullable ดูสัญญาฉบับเต็มใน
[ADR 0002](../adr/0002-workflow-interface-contract.md) และดูรูปแบบที่แน่นอนใน
[Workflow Definition Schema](workflow-definition.schema.json) (`$defs.workflowInterface`)

```json
{
  "interface": {
    "schema_version": 1,
    "input_schema": {
      "type": "object",
      "properties": {"topic": {"type": "string", "minLength": 1}},
      "required": ["topic"],
      "additionalProperties": false
    },
    "sample_input": {"topic": "AI"},
    "outputs": [{"key": "notes", "kind": "text", "title": "Notes"}],
    "primary_output": "notes"
  }
}
```

- `input_schema` เป็น **profile ที่มีขอบเขตจำกัด** ไม่ใช่ JSON Schema เต็มรูปแบบ: `type`,
  `properties`, `required`, `additionalProperties` (boolean), `items`, `enum`,
  `const`, `minLength`/`maxLength`/`minimum`/`maximum`/`minItems`/`maxItems`,
  และ annotation-only `title`/`description`/`default`/`examples` ไม่รองรับ `$ref`,
  combinator (`oneOf`/`anyOf`/`allOf`/`not`/`if`-`then`-`else`), `pattern`, หรือ
  `format` — keyword ที่ไม่รู้จักหรือไม่รองรับจะถูก reject ทั้งหมด ไม่มีการเพิกเฉยแบบเงียบ ๆ
  root ต้องประกาศ `"type": "object"` เท่านั้น ขอบเขต: ความลึก ≤ 16, property รวม ≤ 256,
  แต่ละ list ของ `required`/`enum` ≤ 256 รายการ, `title` ≤ 256 / `description` ≤ 2048
  Unicode code point ขนาด `interface` และ `sample_input` แบบ serialize แล้วจำกัดที่
  64 KiB แต่ละอัน
- **Business input** คือ input ทั้งหมดของ run ลบด้วย reserved key ระดับบนสองตัวเท่านั้น
  (`_meta`, `_trigger_chain`) — ไม่ใช่ทุกคีย์ที่ขึ้นต้นด้วย underscore effective input
  ทั้งหมดของ run (รวม reserved key หลัง merge `default_reply`) จำกัดที่ 1 MiB
- `sample_input` เมื่อมี ต้อง conform กับ `input_schema` และต้องเป็นข้อมูล
  **สังเคราะห์ (synthetic)** — เป็นเอกสาร/ข้อมูลทดสอบเท่านั้น ห้ามใส่ข้อมูลลับหรือข้อมูลส่วนบุคคล
  จริง และไม่ถูก merge เข้า production run แบบเงียบ ๆ เด็ดขาด
- `outputs[].key` ต้องตรงกับ `^[A-Za-z_][A-Za-z0-9_]{0,127}$` ผลิตโดย worker node
  เพียงตัวเดียว และ `kind` (`text`/`json`) ต้องตรงกับ `output_format` ของ node นั้น
  output ทุกตัวเป็น **แค่ความเป็นไปได้ ไม่ใช่การรับประกัน** — graph แตกสาขาได้ ดังนั้น
  output ที่หายไปจะไม่ทำให้ run ที่สำเร็จอยู่แล้วล้มเหลว และทุก artifact (ไม่ว่าจะประกาศไว้
  หรือไม่) ยังคงไหลผ่าน polling และ webhook รูปแบบเดิม `primary_output` เมื่อมี จะระบุ
  คีย์ใน `outputs[]` หนึ่งตัวเป็น client hint — ไม่สร้าง execution dependency
- Atlas cross-check interface ที่ save กับ graph: ทุก path `{input.*}` ที่ถูกอ้างอิงต้อง
  เป็นไปได้ภายใต้ schema (schema แบบปิดห้ามทำให้ path ที่ถูกอ้างอิงเป็นไปไม่ได้) และทุก path
  ที่ prompt ของ node **start** ของ graph อ้างอิงต้องถูกประกาศและ required ในทุก
  object segment (แต่ละ segment ระดับกลางต้องเป็น `"type": "object"` เท่านั้น ห้าม nullable
  หรือ union แบบผสม) — กฎนี้ใช้กับ manager start node ด้วย เพราะตอนนี้ manager prompt
  render `{input.*}`/`{artifact.*}`/`{run.*}`/`{node.*}` เหมือน worker prompt แล้ว
  (ก่อนหน้านี้ prompt ที่ manager เขียนไม่เคยถูกแทนค่าเลย — ดู prerequisite fix ใน ADR 0002)
  path ที่ใช้เฉพาะ downstream/conditional ยังคงเป็น optional ได้
- `PUT` ใช้แพทเทิร์นเดียวกับ `default_reply`: ไม่ส่ง `interface` มา = คงค่าที่ save ไว้,
  ส่ง `null` ชัดเจน = ล้างค่า, ส่งเป็น object = แทนที่หลัง validate ถ้า `graph`
  เปลี่ยนขณะที่ไม่ได้ส่ง `interface` มา interface **ที่ save ไว้** จะถูก revalidate กับ
  graph ที่ merge แล้วก่อนเขียนจริง เปลี่ยนแค่ `interface` อย่างเดียวก็ยังผ่าน
  `expected_version` และเพิ่ม version ของ definition ครั้งเดียวเหมือนเดิม
- `POST /api/workflows/{id}/validate` รับ `interface` ใน body แบบ additive (merge
  เหมือน `graph`/`policy`) เมื่อไม่ส่งมาจะ validate interface ที่ save ไว้กับ graph ที่ส่งมา
  `default_reply` ยังคงไม่ถูกรวมใน endpoint นี้เหมือนเดิม

### การส่งไฟล์ระหว่าง node (`push_files`, T9b)

edge สามารถส่งต่อไฟล์ที่เก็บไว้ก่อนหน้า (ดู `collect_files`, T9a) ให้ worker
**ตัวถัดไป** ก่อนที่ job ของ node ปลายทางจะเริ่ม — เพื่อให้สาย
Coder→Reviewer หรือ Reporter→Anchor ส่งต่อผลงานจริง ไม่ใช่แค่ข้อความ เปิดใช้แบบ
opt-in ต่อ workflow:

```json
{
  "policy": {"file_handoff": true},
  "graph": {
    "nodes": [
      {"id": "coder", "type": "worker", "role": "coder", "collect_files": ["src/app.py"]},
      {"id": "reviewer", "type": "worker", "role": "reviewer", "prompt": "ตรวจไฟล์ใน {files_dir}"}
    ],
    "edges": [{"from": "coder", "to": "reviewer", "condition": {"type": "always"}, "push_files": ["files.coder.*"]}]
  }
}
```

- **ต้องตั้ง `policy.file_handoff`** สำหรับ edge ที่มี `push_files` — ตรวจทั้งตอน
  save (validation error) และเป็น runtime guard ปิดเป็นค่าเริ่มต้น
- edge ที่มี `push_files` ออกจาก `human_gate` ได้ด้วย: push intent ถูกเก็บใน
  counters ของ run (persisted) ตั้งแต่ตอน edge ถูก take จึงรอดข้ามการส่งต่อไปยัง
  runner thread ใหม่หลังการอนุมัติ/เลือกทางที่ gate (และรอด Atlas restart กลางคัน)
  บิลด์ก่อนหน้านี้ทำ intent ของ edge จาก gate หายเงียบ
- `push_files` เป็นรายการ glob ของ artifact key จับกับ `file_ref` artifact ที่เก็บไว้
  (คีย์ `files.<node_key>.<relpath>`)
- **เพิ่มอย่างเดียวและถูกจำกัดขอบเขต (additive + jailed)** Atlas ส่งไฟล์ผ่าน
  `POST /v1/inputs` ที่ยืนยันตัวด้วย Bearer ของ worker ไฟล์ลงใต้
  `inputs/incoming/<run_id>/<node_key>/…` — อยู่ใน jail ปลายทางค่าเริ่มต้น `inputs/`
  ของ thClaws — และ API นี้ไม่มีคำสั่ง delete/replace จึงทับไฟล์เดิมของปลายทางไม่ได้
  โทเคน `{files_dir}` ใน prompt ปลายทางจะถูกแทนด้วย prefix นั้น
- เพดาน = min(`ATLAS_SYNC_MAX_FILES`/`ATLAS_SYNC_MAX_BYTES`, ลิมิต input ของ thClaws
  100 ไฟล์ / 64 MiB) ตรวจครบก่อนส่ง ส่งเพียง **หนึ่ง** request ต่อ edge — API ฝั่ง
  upstream ไม่มี transaction/idempotency key — และ Atlas ต้องได้ ack `written[]`
  ที่ตรงทั้ง path/ขนาด/SHA-256 ของทุกไฟล์ก่อนบันทึก audit `files.pushed` และก่อนสร้าง
  job ปลายทาง ความล้มเหลวใดๆ (transport หรือ ack) จะทำให้ edge ล้มชัดเจน ไม่ใช้
  workspace sync, tar, หรือ `sync_mode` แล้ว: handoff ทำงานได้แม้ worker ปิด sync
- การส่งไฟล์ใช้ deadline เดียวกับการเก็บไฟล์ (`ATLAS_COLLECT_DEADLINE_SECONDS`
  ค่าเริ่มต้น 120 วินาที) batch ใกล้เพดาน (หลายสิบ MiB) บนลิงก์ช้าอาจไม่พอ —
  ปรับ env นี้ได้ deadline ครอบทั้ง request รวมถึงการอ่าน ack

### Validate, Explain, Repair

```bash
curl -sS -X POST "$BASE_URL/api/workflows/wfd_xxx/validate" \
  -H 'content-type: application/json' \
  -d '{"graph":{...},"policy":{...}}'
```

Validate ต้องมี saved workflow ID ก่อน field ที่ไม่ส่งจะใช้ค่าที่บันทึกอยู่ Explain อ่าน
saved definition และใช้ workflow_builder ถ้ามี ไม่เช่นนั้นอธิบายแบบ local Repair รับ
graph/policy/triggers preview และคืน draft ที่ยังไม่บันทึก

### AI Draft

ต้องมี worker role/tag `workflow_builder`:

```bash
curl -sS -X POST "$BASE_URL/api/workflows/draft" \
  -H 'content-type: application/json' \
  -d '{"plain_language_prompt":"Create researcher to writer with max 3 jobs"}'
```

ผล AI ต้องเป็น JSON object เดียวและผ่าน deterministic validation ก่อน API ส่งกลับ
AI endpoint ไม่ Save/Run อัตโนมัติ

ทดลอง AI draft ด้วย `python3 poc/try_ai_draft.py` เมื่อเปิด bypass บน loopback
ให้ใช้ Atlas bearer ที่ถูกต้องผ่าน `--token` หรือ `ATLAS_API_TOKEN` หรือไม่กำหนดทั้งสองค่า
เพื่อเข้าเป็น `local` โดยไม่มี header หากใช้ token เดิมที่ใช้ไม่ได้ หรือ proxy
หรือ tunnel ส่งต่อ `Authorization` ของระบบอื่น เช่น Basic จะได้รับ HTTP 401

ถ้าคำตอบแรกไม่ใช่ JSON object เดียวหรือไม่ผ่าน validation Atlas จะป้อน error
(พร้อม draft ที่ถูกปฏิเสธ) กลับให้ builder แก้เอง 1 ครั้งเท่านั้น — หนึ่ง draft
จึงใช้ builder job สูงสุด 2 งานและอาจใช้เวลานานขึ้นถึงเท่าตัว ถ้า retry สำเร็จ
จะมีข้อความ `Draft needed one self-repair retry…` เพิ่มใน `warnings` ของ draft
ถ้าพลาดซ้ำจะได้ validation error เป็น `400` ตามปกติ ความล้มเหลวเชิงระบบ (ไม่มี
`workflow_builder` หรือ builder job ล้มเอง) ไม่ retry เด็ดขาด นอกจากนี้ context
ที่ส่งให้ builder ระบุ contract ซ้อนในครบ — รูปทรงของ `choices` ใน `human_gate`
(`{"id","label"}`) และ field ที่จำเป็นของ condition แต่ละชนิด — โมเดลจึงไม่ต้องเดา

context ยังระบุ `available_roles` ซึ่งเป็น union ตัวพิมพ์เล็กของ role และ tag ของ
worker ที่ตั้งค่าไว้ และกำชับให้เว้น role ที่จับคู่ไม่ได้หรือใช้ `worker_id` ที่มีจริง
role ที่โมเดลคิดขึ้นเองจะถูก deterministic validation ปฏิเสธ

`trigger_types` เป็น contract map ราย type (ระบุ config key ของแต่ละ type; `manual`
และ `webhook` เป็น config แบบเปิด) มาพร้อมตัวอย่าง `trigger_item` และกฎว่า `triggers`
เป็น list ของ object ที่ใช้ได้เฉพาะคีย์ `type`/`name`/`config`/`enabled` และมีบล็อก
`dsl_boundary` ระบุว่า `node_types`, `condition_types`, `trigger_types`,
`artifact_kinds` เป็นคำศัพท์ชุดปิด — และที่สำคัญคือ **action ไม่ใช่ชุดคำศัพท์**:
การส่งอีเมล เรียก API หรือจัดกลุ่มค่า ล้วนเป็น `worker` node ดังนั้นการที่ทำไม่ได้
คือ "ไม่มี worker ที่มีความสามารถนั้นใน roster" ไม่ใช่ข้อจำกัดของ Atlas นอกจากนี้ยัง
บอกวิธีแตกสาขาตามตัวเลข (ให้ worker จัดค่าเป็น bucket artifact แล้วใช้
`artifact_equals` / `artifact_in`), บอกว่า GRAPH ไม่มี node/condition/trigger สำหรับ timer/reminder/escalation — ส่วนกฎเชิงเวลาบน human gate เป็นเรื่องของ policy ไม่ใช่โครงสร้างกราฟ และแม็ปไปที่ `policy.approval_overdue_hours` (ดูหัวข้อการเตือน approval ที่ค้าง) — และให้ใส่
สิ่งที่โมเดลไม่ได้ลงใน `warnings` พร้อมคืน draft ส่วนที่เหลือตามปกติ

คำตอบของโมเดลสองรูปแบบจะถูก normalize แทนการเสีย retry: คำตอบที่ห่อด้วย
```` ```json ```` จะถูกแกะ fence แล้ว parse และ item ใน `triggers` ที่ไม่ใช่ object
จะถูกตัดทิ้งพร้อมเพิ่ม `warnings` ที่ยกค่าที่ตัดออกมาแสดง ทั้งสองอย่างไม่มีผลกับ input
ของ client — `triggers` ที่ส่งเข้า `POST /api/workflows` ยังถูกตรวจเข้มเหมือนเดิม และ
`triggers` ที่ไม่ใช่ list ยังคงเป็น `400`

`POST /api/workflows/suggest-workers` ทำงานแบบ local ได้ถ้าไม่มี AI worker และรับ
`{"graph":...,"policy":...}` ข้อเสนออ้างได้เฉพาะ worker/workspace ID ที่มีจริง

## 8. Workflow Runs และ Events

### เริ่ม run

```bash
curl -sS -X POST "$BASE_URL/api/workflow-runs" \
  -H 'content-type: application/json' \
  -d '{"workflow_definition_id":"wfd_xxx","input":{"topic":"AI"}}'
```

ตอบ `202` Run states: `running`, `paused`, `waiting_for_human`,
`recovery_required`, `succeeded`, `failed`, `cancelled`

`execution_mode` เป็น optional รับได้เฉพาะ `test` หรือ `production` (ค่าอื่นได้ `400`)
ถ้าไม่ส่งจะถือเป็น `production` — caller เดิมจึง fail closed กับ workflow ที่เป็น `draft`
status ของ workflow เป็นตัวตัดสิน: `draft` ยอมเฉพาะ `"execution_mode":"test"`,
`active` ยอมทั้งสองโหมด, `disabled` ไม่ยอมทั้งคู่ การปฏิเสธเป็น `409` พร้อม body
แบบ machine-readable ที่เสถียร และไม่สร้าง run:

```json
{"error":"workflow_not_runnable","reason":"draft_requires_test_mode","status":"draft"}
```

`reason` เป็นหนึ่งใน `draft_requires_test_mode`, `workflow_disabled` หรือ
`status_not_runnable` ส่วน run ที่เกิดจาก trigger เริ่มในโหมด production เสมอ ดังนั้น
workflow ที่เป็น draft หรือ disabled จะไม่มีวันรันจาก trigger; การปฏิเสธถูกบันทึกเป็น
event `failed` ของ trigger โดยข้อความ error ระบุ `workflow_not_runnable`

ถ้า workflow เป้าหมายมี [interface](#7-workflow-definitions-และ-ai-builder) การเรียกนี้จะ
validate `input` ก่อนสร้าง run ใด ๆ: business projection (ตัด `_meta`/`_trigger_chain`
ออก) จะถูกตรวจกับ `interface.input_schema` และ effective input ทั้งหมด (หลัง merge
`default_reply`) ต้องไม่เกิน 1 MiB input ที่ไม่ผ่านจะได้ `400` โดยไม่สร้าง run, runtime
node, event, job หรือ audit ใด ๆ `expected_workflow_version` (integer บวก, optional)
จะถูกเทียบกับ definition แถวเดียวกัน ถ้าไม่ตรงจะได้ `409` โดยไม่สร้าง run ทั้งสองกฎนี้
ทำงานก่อน business-schema validation — `_meta` envelope ที่ไม่ valid จะเป็น `400`
เสมอไม่ว่า `expected_workflow_version` จะเป็นอย่างไร และเมื่อ `_meta` valid แล้ว version
ที่ stale จะเป็น `409` แม้ว่า `input` เองจะไม่ผ่าน business validation ด้วยก็ตาม workflow
ที่ไม่มี interface หรือ request ที่ไม่ส่ง `expected_workflow_version` มา จะมีพฤติกรรมเดิม
ทุกประการ response ของทุก run ที่ผูกกับ definition จะมี `interface_snapshot` และ
`workflow_version_snapshot` เสมอ — ค่าที่ run ใช้เริ่มต้นจริง ไม่ถูกกระทบแม้ definition
จะถูกแก้หรือลบภายหลัง

### เริ่มแบบ held run (แนบไฟล์ก่อนค่อยเริ่ม)

```bash
curl -sS -X POST "$BASE_URL/api/workflow-runs" \
  -H 'content-type: application/json' \
  -d '{"workflow_definition_id":"wfd_xxx","input":{},"hold":true}'
curl -sS -X POST "$BASE_URL/api/workflow-runs/wfr_xxx/files?key=upload_report" \
  -H 'content-type: application/pdf' -H 'X-Filename: report.pdf' \
  --data-binary @report.pdf
curl -sS -X POST "$BASE_URL/api/workflow-runs/wfr_xxx/resume" \
  -H 'content-type: application/json' -d '{}'
```

`"hold": true` สร้าง run ในสถานะ `paused` ตั้งแต่เกิด (event `run_created_held`,
audit `workflow.run_created_held`) และจะไม่มีอะไรถูก execute จนกว่าจะสั่ง resume
อย่างชัดแจ้ง — การอัปโหลดไฟล์จึงไม่มีทางแข่งกับการ dispatch node แรก ค่า `hold`
ที่ไม่ใช่ JSON boolean จะได้ `400` การ validate interface/input และ
`expected_workflow_version` ทำงานเหมือนการเริ่มแบบทันทีทุกประการ วิธีนี้แทนที่
workaround เดิมที่ต้องอัปโหลดระหว่างที่ intake node ยังรันถ่วงเวลาอยู่

หมายเหตุ `X-Filename`: ค่าใน HTTP header เป็น Latin-1 บนสายส่ง และ `fetch`
ของเบราว์เซอร์จะปฏิเสธทุกไบต์ที่เกิน U+00FF — ชื่อไฟล์ที่ไม่ใช่ ASCII (เช่น
ภาษาไทย) จึงต้องส่งแบบ percent-encoded (RFC 3986 เช่น `encodeURIComponent`)
Atlas จะ decode กลับตอนรับและเก็บชื่อจริงไว้ใน `metadata.filename` ของ artifact
ส่วนชื่อ ASCII ล้วนที่ไม่มี `%XX` จะผ่านโดยไม่เปลี่ยนแปลง

Filter list:

```text
GET /api/workflow-runs?workflow_definition_id=wfd_xxx&limit=20
```

Run detail มี `run`, runtime `nodes`, traversed `edges`, `approvals` ส่วน lifecycle
events เป็น JSON cursor page ไม่ใช่ SSE ให้เก็บ `next_after` แล้วขอเฉพาะ sequence ที่ใหม่กว่า;
`has_more` บอกว่ายังมีหน้าเพิ่มใน run เดิมหรือไม่:

```text
GET /api/workflow-runs/wfr_xxx/events?limit=500&after=0
```

### Pause, Resume, Recovery และ Cancel

```bash
curl -sS -X POST "$BASE_URL/api/workflow-runs/wfr_xxx/pause"
curl -sS -X POST "$BASE_URL/api/workflow-runs/wfr_xxx/resume" \
  -H 'content-type: application/json' -d '{}'
curl -sS -X POST "$BASE_URL/api/workflow-runs/wfr_xxx/cancel"
```

Atlas บันทึกผลสำเร็จของ node และคิวที่อัปเดตในธุรกรรมเดียวกัน
Resume ปกติใช้ได้จาก `paused` หาก worker หรือ manager node ยังทำงานค้างอยู่ขณะ
Atlas เริ่มใหม่ run ที่ pause ไว้จะเปลี่ยนเป็น `recovery_required` การ resume แบบปกติ
ในสถานะนี้จะได้ 400 พร้อม `{"error":"workflow run requires explicit retry_interrupted authorization"}`
ให้ตั้ง flag ต่อไปนี้เพื่อยอมรับความเสี่ยงที่ side effect จะเกิดซ้ำ

```json
{"retry_interrupted":true}
```

เมื่อ pause, resume ตามปกติ หรือ cancel เปลี่ยนสถานะ ระบบเขียน audit row หนึ่งแถวโดยระบุผู้เรียก
และใช้ action `workflow_run.paused`, `workflow_run.resumed` หรือ `workflow_run.cancelled` ตามลำดับ
แถวของ cancel ระบุ ID ของ approval ที่ค้างและถูกยกเลิกโดยคำขอนั้นใน `details.cancelled_approval_ids`
เมื่อ cancel run ระบบจะขอยกเลิก job ที่ยังทำงานอยู่และเชื่อมกับ attempt ที่ถูกขัดจังหวะด้วย
การอนุญาตให้ retry ระหว่าง recovery ยังคงใช้ `workflow.recovery_retry_authorized`
ปลายทางที่ต้องผ่าน gate ยังปฏิเสธการดำเนินการซ้ำในรอบที่มี attempt ก่อนหน้า รวมถึง
เมื่อ resume ตามปกติหลังล้มเหลวระหว่าง pause ดู
[Worker ที่ต้องผ่าน gate](../concepts-th.md#17-worker-ที่ต้องผ่าน-gate)

## 9. Artifacts และ Files

### Global listing

```bash
curl -sS "$BASE_URL/api/artifacts?limit=50&kind=file_ref"
curl -sS "$BASE_URL/api/artifacts?limit=50&kind=file_ref&include_content=false"
```

window แสดงผลแบบใหม่สุดก่อนข้ามทุก run/job พร้อม filter `run_id`, `job_id`,
`key`, `kind` (ใส่หรือไม่ใส่ก็ได้) โดยปริยายแถวยังรักษา shape เดิมของ `Artifact`
และมี `content` อยู่ สำหรับ dashboard list ที่ต้องการเฉพาะ metadata ให้เพิ่ม
`include_content=false` (หรือ `view=metadata`): แถวจะไม่มี top-level property
`content` และ server ไม่อ่าน/ไม่ serialize inline content สำหรับ list request นั้น
(content ไม่มี size cap การรวมไว้จะเปิดช่องให้ materialize payload ขนาดใหญ่ได้)
ต้องการ inline content แบบ on-demand ให้ใช้ `GET /api/artifacts/{artifact_id}`
และต้องการ bytes ของ `file_ref` ให้ใช้ `GET /api/artifacts/{artifact_id}/content`
response เป็น `{"artifacts": [...], "total": N, "limit": M}` — `total` นับ artifact
ทั้งหมดที่ตรง filter โดยคำนวณจาก database snapshot เดียวกับแถวที่คืน เพื่อให้ UI
บอกได้ตรง ๆ ว่า "แสดงล่าสุด M จาก N" ผู้ใช้งานที่ต้องเห็นครบทุกตัวแบบไม่ถูกตัด ให้ใช้
`/api/workflow-runs/{run_id}/artifacts` และ `/api/jobs/{job_id}/artifacts` เช่นเดิม
`include_content` รับเฉพาะค่า boolean เท่านั้น ส่วน `view` รับเฉพาะ `full` หรือ
`metadata`; หากส่ง selector ทั้งสองตัวต้องสอดคล้องกัน (`true` + `full` หรือ
`false` + `metadata`) ค่าไม่ถูกต้องหรือขัดแย้งกันจะตอบ `400`

### Inline artifact

```bash
curl -sS -X POST "$BASE_URL/api/artifacts" \
  -H 'content-type: application/json' \
  -d '{
    "run_id":"wfr_xxx",
    "key":"fact_check",
    "kind":"json",
    "content":{"verdict":"approved"},
    "metadata":{"source":"manual"}
  }'
```

Kinds: `text`, `json`, `markdown`, `file_ref`, `summary`, `decision` สำหรับ JSON
response API decode content กลับเป็น object/list ห้ามสร้าง `file_ref` ด้วย inline API หาก
ต้องการ download จริง ให้ใช้ file upload endpoint

ฟิลด์ `classification` (ไม่บังคับ: `public`, `internal`, `confidential`, `secret`)
ใช้ติดป้ายชั้นความลับของข้อมูล ระบบ validate ตอนสร้างและเก็บเป็น
`metadata.classification` ค่าอื่นนอกเหนือจากนี้จะได้ `400`

### File upload

เป็น direct binary body ไม่ใช่ multipart หรือ base64:

```bash
curl -sS -X POST "$BASE_URL/api/workflow-runs/wfr_xxx/files?key=contract" \
  -H 'content-type: application/pdf' \
  -H 'x-filename: contract.pdf' \
  --data-binary @contract.pdf
```

- `key` ต้อง match `[A-Za-z_][A-Za-z0-9_.-]{0,127}`
- `Content-Length` ต้องมี; curl ใส่ให้โดยปริยาย
- default limit 10 MiB ปรับด้วย `ATLAS_MAX_UPLOAD_BYTES`
- response เป็น `file_ref` พร้อม filename, media_type, size, SHA-256
- upload ผูกไฟล์กับ run แต่ไม่ส่งเข้า worker workspace และ worker ไม่อ่านอัตโนมัติ
- **run ต้องยังไม่จบ** run ที่อยู่ในสถานะ terminal (`succeeded`, `failed`,
  `cancelled`) จะได้ `409` และไม่เก็บอะไรเลย เพราะไฟล์นั้นไม่มีทางถูก push ไปยัง worker
  หรือถูก node อ่านอีกแล้ว การตอบ `201` จึงเหลือไว้แค่ artifact ค้างที่ดูเหมือนแนบสำเร็จ
  ส่วนสถานะที่ยังไม่จบทุกสถานะ (รวม `paused` และ `waiting_for_human`) ยังอัปโหลดได้ตามเดิม
  — แนบไฟล์ตอน run ถูก hold ไว้ แล้วค่อย resume การตรวจนี้ทำซ้ำแบบ atomic พร้อมกับตอน
  insert artifact ดังนั้นถ้า run ถูก cancel (หรือจบเอง) ระหว่างที่ body ยังส่งไม่หมด ก็จะได้
  `409` และไม่มีอะไรค้างไว้เช่นกัน

Download:

```bash
curl -OJ "$BASE_URL/api/artifacts/art_xxx/content"
```

Content endpoint ใช้ได้เฉพาะ artifact `file_ref`

## 10. Approvals

```text
GET /api/approvals?state=pending&run_id=wfr_xxx&eligible=me&limit=100
```

ตัวกรองเสริม `eligible=me` ทำงานร่วมกับ `state` และ `run_id` ก่อนเรียงรายการใหม่สุด
ขึ้นก่อนและจำกัดจำนวน หากละ `state` ระบบจะคืนทุกสถานะ ตัวกรองคืน restricted approval
ที่มี account ID ของผู้เรียกในรายการที่บันทึกไว้และผู้เรียกยังมีสิทธิ์ตัดสินปัจจุบัน ส่วน
legacy approval แสดงสำหรับผู้มีสิทธิ์ตัดสินทุกคน รวมถึง `legacy` และ `local`
สิทธิ์ override เพียงอย่างเดียวไม่ทำให้เข้าตัวกรอง ค่าว่าง ค่าซ้ำ หรือค่าที่ไม่รองรับ
ได้รับ HTTP 400 `{"error":"invalid_eligible_filter"}`

Gate ปกติ:

```bash
curl -sS -X POST "$BASE_URL/api/approvals/apr_xxx/approve"
curl -sS -X POST "$BASE_URL/api/approvals/apr_xxx/reject"
```

Gate แบบมีตัวเลือกต้องใช้ choose ไม่สามารถ approve ตรง ๆ:

```bash
curl -sS -X POST "$BASE_URL/api/approvals/apr_xxx/choose" \
  -H 'content-type: application/json' \
  -d '{"choice":"publish"}'
```

ตัดสินได้ครั้งเดียว โดย run ต้องอยู่ในสถานะ `waiting_for_human` Reject ทำให้ run ล้มเหลว
Approve และ choose คืน HTTP 202 ส่วน reject คืน HTTP 200 ทั้งสามแบบคืน `{approval, run}`

เมื่อเข้า restricted gate ระบบบันทึก account ID ที่มีสิทธิ์สำหรับครั้งนั้นจากผลรวมของบัญชี
active ที่มีสิทธิ์ตัดสินและตรงกับ username หรือ role ใน graph snapshot ของ run
ระบบข้ามชื่อที่ไม่ตรงกับบัญชีที่ active และมีสิทธิ์ตัดสินแล้ว เมื่อ `exclude_requester: true`
ระบบบันทึกและตัดบัญชีผู้ขอเริ่ม run ออก แม้บัญชีดังกล่าวไม่ตรงกับ selector
การเริ่มโดยตรงและการสั่ง fire trigger ผ่าน API ใช้บัญชีที่ยืนยันตัวตน ซึ่งอาจเป็น
relay service account การ hold หรือ resume ยังคงใช้ผู้ขอเดิม กรณีที่เริ่มโดยไม่มี
account ID เริ่มจาก scheduler หรือระบบภายในของ Atlas หรือเป็น run ก่อน G1
ที่ไม่มีข้อมูลผู้ขอ จะไม่มีบัญชีที่ต้องตัดออก
การ insert ซ้ำใช้ snapshot ทั้งสองชุดเดิม เมื่อเข้า gate ครั้งใหม่จึงสร้าง snapshot ใหม่

การตัดสิน restricted approval ในฐานะสมาชิกต้องใช้ account ID ที่บันทึกไว้ โดยบัญชีต้อง
active และยังมีสิทธิ์ตัดสิน การเปลี่ยนชื่อบัญชียังคงสิทธิ์เดิม ส่วนบัญชีใหม่ที่ใช้ชื่อเดิม
ไม่ได้รับสิทธิ์ดังกล่าว เมื่อเปิดใช้งานบัญชีเดิมอีกครั้งและมีสิทธิ์ตัดสิน บัญชีนั้นกลับมาตัดสินได้
`local` และ `legacy` ตัดสิน legacy approval ได้ รวมถึง approval จาก policy
iteration และรายการที่สร้างก่อน G1 ส่วน restricted approval ต้องใช้บัญชีจริง
admin ที่ active มีสิทธิ์ตัดสิน และอยู่นอกกลุ่มที่บันทึกไว้ สามารถส่ง
`{"override":true,"reason":"Documented exception"}` สำหรับ choose ให้ส่ง
`choice` เป็น string ที่ไม่ว่างใน object เดียวกันด้วย ผู้ขอที่ถูกตัดออกไม่มีสิทธิ์ override

หลังยืนยันตัวตน ผ่าน route RBAC และพบ restricted approval ที่อ้างถึงแล้ว ระบบตรวจ
สิทธิ์ก่อนตรวจสถานะหรือตัวเลือก admin ที่มีคุณสมบัติอื่นครบต้องส่ง JSON boolean
`override: true` หากไม่ส่ง body หรือ body ผิดรูปแบบ ไม่ใช่ object หรือใช้ค่า override
อื่น จะได้รับ HTTP 403 `{"error":"approval_not_eligible"}` เช่นเดียวกับการปฏิเสธสิทธิ์
กรณีอื่น เมื่อเลือก override ระบบตรวจเหตุผลก่อนตรวจสถานะหรือตัวเลือก เหตุผลต้องเป็น JSON
string ที่เข้ารหัส UTF-8 ได้ และมี 1–500 Unicode code points หลังตัด whitespace ด้วย
Python `str.strip()` เหตุผลที่ขาดหาย เป็น null ไม่ใช่ string ว่าง ยาวเกิน หรือมี Unicode
ที่เข้ารหัสไม่ได้ จะได้รับ HTTP 400 `{"error":"invalid_override_reason"}`
ระบบบันทึก audit ทุกครั้งที่ปฏิเสธด้วยสองกรณีนี้ ผู้มีสิทธิ์ที่บันทึกไว้และผู้ตัดสิน
legacy approval ส่งฟิลด์ override มาได้โดยระบบจะข้ามฟิลด์เหล่านี้ และข้าม body
สำหรับ approve/reject ของผู้เรียกกลุ่มดังกล่าว สัญญาข้อผิดพลาดของ authentication,
route RBAC, legacy approval และ ID ที่ไม่พบคงเดิม

Approval ที่ API ส่งกลับทุกแห่งมี `decided_by`, `decided_by_username` และ
`decided_via` ซึ่งเป็น nullable โดยระบุ account ID, username ณ เวลาตัดสิน
และวิธีตัดสิน `eligible`, `admin_override` หรือ `legacy` การตัดสินด้วย identity
ที่ไม่มี account ID จะมี ID และ username เป็น null และวิธีเป็น `legacy`
รายการ pending, cancelled และที่ตัดสินก่อน G1 มีฟิลด์ทั้งสามเป็น null
การเปลี่ยนชื่อหรือลบบัญชีในภายหลังไม่เปลี่ยนข้อมูลที่บันทึกไว้ API ยังแสดง `reason`
ที่ผู้สร้าง gate ระบุ เหตุผลของ override อยู่ใน audit เท่านั้น ส่วน ID ของผู้มีสิทธิ์
ID ที่ถูกตัดออก และผู้ขอเริ่ม run เป็นข้อมูลภายใน

embedded console ยังให้ `approver` อ่านข้อมูลได้อย่างเดียว ผู้ใช้ role นี้ตัดสินผ่าน
API และ admin ทำ override ผ่าน API จนถึง Flow Designer U1 ปุ่มตัดสินเดิมของ
console ไม่ส่งคำขอ override

## 11. Workflow Triggers

### สร้าง trigger

```bash
curl -sS -X POST "$BASE_URL/api/workflow-triggers" \
  -H 'content-type: application/json' \
  -d '{
    "workflow_definition_id":"wfd_xxx",
    "name":"Every 15 minutes",
    "type":"schedule",
    "config":{"interval_minutes":15},
    "enabled":true
  }'
```

Type/config:

- `manual`: `{}`
- `webhook`: `{}`
- `schedule`: `{"interval_minutes":15}` หรือ `{"daily_time":"09:30"}` ตาม local
  timezone ของ Atlas host
- `workflow_run_completed`: filter `source_workflow_definition_id`, `state`
- `artifact_created`: filter `source_workflow_definition_id`, `key`, `kind`
- `worker_status_changed`: filter `worker_id`, `status`

Trigger object ที่ API ส่งกลับ รวมถึงผล pack import และ fire มีฟิลด์ read-only
`created_by` (account ID) และ `created_by_username` ระบบบันทึกทั้งสองฟิลด์เมื่อ
สร้าง trigger รวมถึง pack import ที่ยืนยันตัวตนแล้ว หากสร้างโดยไม่มี account ID
ไม่มีผู้เรียก หรือสร้างก่อน G1 ทั้งสองฟิลด์จะเป็น null การแก้ trigger เปลี่ยนชื่อบัญชี
หรือลบบัญชี ไม่เปลี่ยนค่าที่บันทึกไว้ ฟิลด์ทั้งสองไม่อยู่ใน trigger input หรือ pack export

### Fire และ dedupe

```bash
curl -sS -X POST "$BASE_URL/api/workflow-triggers/wtr_xxx/fire" \
  -H 'content-type: application/json' \
  -d '{"payload":{"topic":"AI"},"dedupe_key":"event-001"}'
```

ยิงเองได้เฉพาะ manual/schedule/webhook Internal trigger สามชนิดถูกยิงโดย Atlas เท่านั้น
ส่ง `dedupe_key` เดิมซ้ำจะได้ event state `ignored` แทนการสร้าง run ซ้ำ

PUT เป็น partial update; เมื่อ type/config เปลี่ยน server คำนวณ `next_fire_at` ใหม่
Trigger event states ที่พบบ่อยคือ `received`, `started`, `ignored`, `failed`

ถ้า workflow เป้าหมายมี interface `fire` จะส่ง `payload` ผ่าน validator ตัวเดียวกับที่
`POST /api/workflow-runs` ใช้ payload ที่เป็น **object** แต่ไม่ผ่าน `_meta`/business-schema
validation ยังคงตอบ `202` เหมือนเดิม: trigger event จะถูกบันทึกเป็น `failed` พร้อม
error ที่ระบุ path, `run` เป็น `null`, และไม่มีการสร้าง run หรือ runtime work ใด ๆ —
dedupe-claim และการบันทึก received/failed แบบเดิมไม่เปลี่ยนแปลง payload ที่**ไม่ใช่
object** ยังคงได้ `400` แยกต่างหากเหมือนเดิม ก่อนที่จะมีการบันทึก trigger ใด ๆ (ไม่มี event
ถูกสร้าง) v1 ยังไม่เพิ่ม `expected_workflow_version` ระดับ trigger — เลื่อนไปทำภายหลัง
(ADR 0002) trigger แบบ fixed-payload (schedule หรือ internal event trigger) ที่ไม่มีทาง
satisfy interface ได้ จะบันทึก event เป็น `failed`, ไม่สร้าง run, และยังคงเดินหน้า
`next_fire_at`/`last_fired_at` ตามปกติ ไม่ค้างที่ slot เดิม

Run object ที่ API ส่งกลับสำหรับ run ใหม่ที่เริ่มจาก trigger มีข้อมูลยืนยันที่มา
`trigger: {id, created_by, created_by_username}` ซึ่งระบุ trigger ID และผู้สร้าง
ตามค่าที่บันทึกไว้ ครอบคลุมการเริ่มแบบ manual, webhook, schedule และ internal
รวมถึง run ที่ซ้อนอยู่ในผล fire การควบคุม run และการตัดสิน approval ส่วน run
ที่เริ่มโดยตรงและ run เก่าที่ไม่มีข้อมูลที่มาจะไม่มีฟิลด์ `trigger`
ผู้มีสิทธิ์ `read` อ่านข้อมูลนี้ได้ ระบบเก็บแยกจาก business input, worker payloads
และ completion webhooks ตาม
[มติข้อ 12 ใน ADR 0004](../adr/0004-gate-required-workers.md#owner-decisions-2026-12-01)
run ที่เริ่มจาก `POST /api/workflow-triggers/{trigger_id}/fire` ใช้ตัวตนของผู้สั่ง fire
เป็นผู้ขอภายในสำหรับ trigger ทุกชนิดที่ route รองรับ รวมถึง trigger ที่นำเข้าจาก pack
Atlas ใช้ account ID หรือใช้ `system:local` / `system:legacy` สำหรับผู้เรียกที่ไม่มี
account ID บัญชีผู้สั่ง fire ไม่มีสิทธิ์ตัดสินหรือ override gate ที่กำหนด
`exclude_requester: true` ส่วน scheduler และ internal event ของ Atlas ใช้
`system:trigger` จึงไม่มีบัญชีที่ต้องตัดออก ข้อมูลผู้สร้าง trigger ใช้ยืนยันที่มาเท่านั้น

## 12. Audit

```bash
curl -sS "$BASE_URL/api/audit?limit=100"
```

แต่ละ entry แบบ JSON มี `id`, `action`, `actor`, `resource_type`, `resource_id`, `details`,
`created_at`, `prev_hash` และ `row_hash`
คำขอที่ยืนยันตัวตนด้วยบัญชีใช้ username ส่วน legacy bearer ที่กำหนดใช้ `legacy`
dev bypass ที่ไม่มี header และงานเบื้องหลังตามค่าเริ่มต้นใช้ `local` ไม่มี endpoint
สำหรับลบ audit ซึ่งเป็นแบบ append-only

Approval audit ใช้ approval ID เป็นคีย์ ระบบบันทึก `approval.admin_override`
พร้อมกับการตัดสินที่สำเร็จ โดยมี `run_id`, `node_key`, `caller_user_id`,
`decision` และ `reason` หลังตัด whitespace ทุกครั้งที่ปฏิเสธสิทธิ์หรือเหตุผล
ระบบบันทึก `approval.decision_denied` ด้วยฟิลด์ระบุรายการเดียวกันโดยละเหตุผล
กรณีเหตุผลไม่ถูกต้องเพิ่ม `error: "invalid_override_reason"` ค่า `decision`
ของการพยายามตัดสินหรือผลที่บันทึกคือ `approved`, `rejected` หรือ `chosen`

Audit ของข้อกำหนด gate อ้างอิง worker ID

- `worker.gate_required_changed` บันทึก `{old,new}` เป็น boolean ในธุรกรรมเดียวกับการเปลี่ยน flag
- `worker.gate_required_denied` บันทึก `source` เป็น `job`, `route_preview`,
  `workflow`, `handoff` หรือ `builder` พร้อม `run_id` และ `node_key` หากมี
  การปฏิเสธการดำเนินการซ้ำเพิ่ม `reason: "recovery_replay"`, `prior_attempt_ids`
  และ `prior_job_ids` เมื่อทราบค่า Atlas ระบุผู้กระทำจากบริบทของคำขอหรือบริบทที่สืบทอดมา
- `worker.delete` บันทึกค่า boolean เดิมใน `{gate_required}` รวมถึงค่า `false`
  ในธุรกรรมเดียวกับการลบ โดยยังคงข้อจำกัดเรื่องประวัติ job

ระบบบันทึก audit ทุกครั้งที่ปฏิเสธด้วยข้อกำหนด gate นอกเหนือจาก preview
preview ที่ถูกปฏิเสธจะคืน HTTP 403 ทุกครั้ง ส่วน audit บันทึกไม่เกินหนึ่งครั้ง
ต่อ worker ต่อ 60 วินาที โดยนับรวมผู้เรียกทุกราย Atlas ใช้ตารางภายใน process
ที่เก็บรายการที่ยังไม่หมดอายุได้สูงสุด 1,024 รายการ ลบเฉพาะรายการที่หมดอายุ
และงดเพิ่มรายการใหม่เมื่อตารางเต็ม การเริ่มระบบใหม่จะเริ่มนับช่วงเวลาใหม่

สำหรับส่งมอบงาน compliance ใช้ `from`/`to` (วันที่หรือ timestamp แบบ ISO 8601,
รวมค่าขอบช่วง) เพื่อจำกัดช่วงเวลา และ `format=csv` เพื่อ export เป็น CSV — กติกา
เดียวกับ `/api/usage` และใช้สิทธิ์ `audit.read` เหมือนกัน:

```bash
curl -sS -H 'Authorization: Bearer <token>' \
  "$BASE_URL/api/audit?from=2026-06-01&to=2026-06-30&format=csv"
```

`GET /api/audit/verify` ใช้สิทธิ์ `audit.read` (admin หรือ auditor) และตรวจ log ทั้งหมดตาม ID
จากน้อยไปมาก ระบบคืน HTTP 200 พร้อม `{ok, count, head_id, head_hash, first_bad_id}`
`count` คือจำนวนแถวที่จัดเก็บ และค่า head มาจากแถวล่าสุดที่จัดเก็บแม้ `ok` เป็น false
ค่า head ทั้งสองเป็น null เมื่อ log ว่าง และ `head_hash` เป็น null เช่นกันหากอ่านแฮชที่จัดเก็บ
เป็นข้อความไม่ได้ `first_bad_id` เป็น null เมื่อ chain ผ่านการตรวจสอบ หากลบแถวตรงกลาง
`first_bad_id` จะระบุแถวแรกที่ยังอยู่และมีลิงก์ขาด

CSV รูปแบบเดิมไม่มีลายเซ็น ดูการเข้ารหัสแบบ canonical ไฟล์ JSON ที่ลงลายเซ็น
และข้อจำกัดของการตรวจ chain ในฐานข้อมูลที่ [Audit chain](../concepts-th.md#16-audit-chain)

`GET /api/metrics` คืนตัวเลขสรุปเชิงปฏิบัติการสำหรับ dashboard และการ scrape จาก
Fleet — จำนวนตาม state ของ workers/jobs/workflow runs, ยอดรวม definition/trigger/
approval/artifact/usage, `schema_version`, `version`, `time` เป็น aggregate ล้วน
จึงใช้แค่สิทธิ์ `read`:

```bash
curl -sS -H 'Authorization: Bearer <token>' "$BASE_URL/api/metrics"
```

Retention: ลบ artifact ของ run ที่จบแล้ว (terminal) ผ่าน CLI
(`python3 -m atlas.admin purge-artifacts --older-than-days N [--dry-run]`)
ไฟล์ `file_ref` บนดิสก์ถูกลบพร้อมกัน และการ purge ถูกบันทึก audit เป็น
`artifact.purge` ส่วนป้าย `classification` ของ artifact ดูที่หัวข้อ Artifacts

## 13. Usage Metering และ Export

`GET /api/usage` ใช้ได้เฉพาะ `admin` และ `auditor` พารามิเตอร์ `from`/`to`
รับวันที่หรือ timestamp แบบ ISO 8601 และรวมค่าที่ตรงขอบช่วง ส่วน `format`
มีค่าปริยาย `json` และเลือก `csv` ได้

```bash
curl -sS -H 'Authorization: Bearer <token>' \
  "$BASE_URL/api/usage?from=2026-06-01&to=2026-06-30&format=json"
```

JSON response มีรูปแบบ:

```json
{
  "usage": [{
    "id": "usg_xxx",
    "idempotency_key": "run:wfr_xxx",
    "kind": "workflow_run",
    "run_id": "wfr_xxx",
    "job_id": null,
    "node_key": null,
    "worker_id": null,
    "actor": "admin",
    "status": "succeeded",
    "units": 3,
    "seconds": 4.0,
    "started_at": "2026-06-29T10:00:00Z",
    "finished_at": "2026-06-29T10:00:04Z",
    "model": null,
    "tokens_prompt": null,
    "tokens_output": null,
    "created_at": "2026-06-29T10:00:04Z",
    "metadata": {"billing_unit":"workflow_run","billable":true}
  }],
  "totals": {
    "workflow_runs": 1,
    "successful_workflow_runs": 1,
    "jobs": 1,
    "budget_units": 3,
    "wall_seconds": 4.0,
    "job_wall_seconds": 3.0,
    "tokens_prompt": 0,
    "tokens_output": 0,
    "estimated_cost_usd": 0.0
  },
  "from": "2026-06-01T00:00:00Z",
  "to": "2026-06-30T23:59:59Z"
}
```

Atlas สร้าง event แบบ idempotent หนึ่งรายการต่อ terminal job (`units=1`) และ
หนึ่งรายการต่อ terminal workflow run (`units=budget_units_spent`) จำนวน run event
คือ headline workflow-run count ส่วน `metadata.billable` เป็น true เฉพาะ run สำเร็จ
model/token เป็นข้อมูลเพื่อ visibility เท่านั้นภายใต้ BYOK
(`byok_token_counts_billable` ยังเป็น false): `tokens_prompt`/`tokens_output`
เก็บจาก `usage` SSE event ของ worker (thClaws v0.85.0 ขึ้นไป) พร้อม payload เต็มใน
`metadata.measures` และจะเป็น null สำหรับ worker รุ่นเก่า `totals` มียอดรวม
เมื่อ effective model มีอยู่ใน catalogue `/v1/models` ของ worker ระบบจะ snapshot
`effective_model`, แหล่งที่มา (`worker` หรือ `requested`), อัตรา USD ใน
`pricing_snapshot` และ `estimated_cost_usd` ลงใน `metadata` ถ้าอัตราไม่ครบจะคิด
เฉพาะชนิด token ที่มีอัตราและตั้ง `pricing_partial: true`; model ที่เป็น tier-billed
หรือไม่ทราบราคาไม่มี estimate ข้อมูลนี้ใช้เพื่อ visibility เท่านั้น ไม่ใช่ยอดเรียกเก็บ
`totals` มียอดรวม token แบบ additive และ `estimated_cost_usd` ที่อ่านจาก snapshot
ของ event เท่านั้น ราคา worker ปัจจุบันจะไม่ย้อนกลับไป reprice ประวัติ ความผิดพลาด
ของ metering ถูก log แต่ไม่เปลี่ยนผลลัพธ์ job/run

CSV มีหนึ่งแถวต่อ raw event และมีคอลัมน์ `id`, `idempotency_key`, `kind`, `status`,
`units`, `seconds`, `run_id`, `job_id`, `node_key`, `worker_id`, `actor`,
`started_at`, `finished_at`, `model`, `tokens_prompt`, `tokens_output`, `created_at`
และ `metadata` ที่ encode เป็น JSON

ระบบ air-gapped สร้างและตรวจ HMAC-SHA256 envelope ด้วย `ATLAS_SECRET_KEY`:

```bash
ATLAS_SECRET_KEY='<secret>' python3 -m atlas.usage export usage.json \
  --from 2026-06-01 --to 2026-06-30
ATLAS_SECRET_KEY='<secret>' python3 -m atlas.usage verify usage.json
```

ใช้ `--db /path/to/atlas.sqlite` เพื่อแทน `ATLAS_DB` Atlas ส่งออก raw CDR source
เท่านั้น ส่วน Fleet/ระบบ NT ทำ aggregation, rating และ invoicing ภายหลัง

## 14. Deliveries และ Return Path

OB-1 ผูก outbound delivery sender เข้ากับ event `workflow_run_completed`
เดียวกับที่ engine ยิงภายในอยู่แล้ว (ดู
[Input Adapter Contract §7](input-adapter-contract.md#7-return-path-forward-reference)
และ
[Input Adapter & Return Path Plan](../plans/input-adapter-return-path-plan.md))
เมื่อ run ถึงสถานะ `succeeded` หรือ `failed` และ input มี
`_meta.reply.mode: "webhook"` พร้อม `callback_url` Atlas จะ POST ผลลัพธ์ที่เซ็นแล้ว
ไปยัง URL นั้น — เป็น side effect ที่ isolate ความล้มเหลว ไม่มีทางเปลี่ยนผลลัพธ์ของ run เอง

```bash
curl -sS -H 'Authorization: Bearer <operator-token>' \
  "$BASE_URL/api/deliveries?run_id=wfr_xxx"
curl -sS -X POST -H 'Authorization: Bearer <operator-token>' \
  "$BASE_URL/api/deliveries/dlv_xxx/retry"
curl -sS -X POST -H 'Authorization: Bearer <operator-token>' \
  "$BASE_URL/api/workflow-runs/wfr_xxx/deliver"
```

Body ที่เซ็นแล้ว:

```json
{
  "delivery_id": "dlv_xxx",
  "run_id": "wfr_xxx",
  "state": "succeeded",
  "correlation_id": "line:U1234:msg-4f2a",
  "artifacts": [{"key": "reply_letter", "kind": "text", "content": "…"}],
  "signed_at": "2026-07-01T09:13:11Z"
}
```

เซ็นด้วย header `X-Atlas-Signature: sha256=<hex>` — HMAC-SHA256 บน
`ATLAS_SECRET_KEY` primitive เดียวกับ signed usage export
([§13](#13-usage-metering-และ-export)) คำนวณจาก bytes ที่ POST จริง
`callback_url` ต้อง resolve ไปยัง host ที่อยู่ใน `ATLAS_OUTBOUND_ALLOWLIST`
(hostname หรือ CIDR คั่นด้วย comma; จับคู่แบบ exact hostname หรือทุก address
ที่ resolve ได้ต้องอยู่ใน CIDR ที่ allowlist ไว้) **allowlist ว่าง = ปิด
outbound delivery ทั้งหมด** (secure default โดยปริยาย) เป้าหมายที่ไม่ผ่าน
allowlist หรือเป็น private address จะถูกบันทึกเป็น `blocked` และไม่ส่งเลย
ถ้าไม่ตั้ง `ATLAS_SECRET_KEY` ก็ปฏิเสธการส่งเช่นกัน (ไม่ส่งแบบไม่เซ็นเด็ดขาด)

`status` มีค่า `pending`, `delivered`, `failed`, หรือ `blocked` ความพยายามที่ล้มเหลว
จะ retry แบบ backoff สั้นและมีขอบเขต จนถึง `ATLAS_OUTBOUND_MAX_ATTEMPTS`
(ปริยาย 5, `ATLAS_OUTBOUND_TIMEOUT` วินาทีต่อครั้ง ปริยาย 10) ก่อนจะกลายเป็น
`failed` (dead-letter) `delivery_id` คงที่ทุกครั้งที่ retry เพื่อให้ผู้รับ dedupe ได้
`POST /api/deliveries/{delivery_id}/retry` ให้ delivery ที่ `failed` หรือ
`blocked` ลองใหม่แบบมีขอบเขตอีก 1 ครั้ง (ตรวจ allowlist ปัจจุบันซ้ำ);
`POST /api/workflow-runs/{run_id}/deliver` ส่งซ้ำโดยใช้
`_meta.reply.callback_url` ของ run เอง ไม่ว่า `mode` เดิมจะเป็นอะไร `POST /api/workflow-runs/{run_id}/deliver` ต้องการให้ run เสร็จสิ้นแล้ว ส่วน
`POST /api/deliveries/{delivery_id}/retry` ไม่ต้อง — การเตือน `approval_overdue` เป็นของ run
ที่ยัง `waiting_for_human` อยู่โดยนิยาม

ถ้า `_meta.reply` ที่ persist แล้วไม่มีหรือ `mode: "none"` adapter จะ poll
`GET /api/workflow-runs/{run_id}` จนถึงสถานะ terminal แล้วอ่าน
`GET /api/workflow-runs/{run_id}/artifacts` แทน

### การเตือน approval ที่ค้าง (Approval SLA)

approval ของ `human_gate` ที่ยังไม่ถูกตัดสินจนเกินเกณฑ์เวลาที่ตั้งไว้ จะสร้าง delivery
ที่เซ็นแล้วบน ledger เดียวกัน ไม่ต้องมีใคร poll Atlas — scheduler tick ตัวเดียวกับที่
เดิน schedule trigger จะนับอายุ approval ที่ค้างให้ด้วย ฝั่งผู้รับจึงไม่ต้องมี credential
สำหรับเรียกเข้า Atlas

ตั้งปลายทางและเกณฑ์แบบรวมด้วย `ATLAS_APPROVAL_WEBHOOK_URL` และ
`ATLAS_APPROVAL_OVERDUE_HOURS` (คั่นด้วยจุลภาค เช่น `48,120`) และ override ราย workflow
ได้ด้วย `policy.approval_webhook_url` กับ `policy.approval_overdue_hours` (list ของจำนวนเต็มบวก ห้ามว่าง เรียงจากน้อยไปมาก และห้ามซ้ำ) — เหมาะกับกรณีหลายแผนกใช้ Atlas ตัวเดียวกัน
**ถ้าไม่ได้ตั้ง URL ไว้เลย การกวาดจะไม่ทำงานและไม่ส่งอะไรทั้งสิ้น** URL ถูกตรวจกับ
`ATLAS_OUTBOUND_ALLOWLIST` ตอนส่งเหมือน delivery อื่นทุกตัว คนเขียน workflow จึงชี้ได้
เฉพาะ host ที่ operator อนุญาตไว้แล้ว และระบบอ่าน policy ของ definition ปัจจุบัน ไม่ใช่
`policy_snapshot` ของ run การแก้ URL ที่ตั้งผิดจึงมีผลกับ approval ที่ค้างอยู่แล้วทันที

แต่ละเกณฑ์แจ้งเตือนครั้งเดียว ติดตามด้วย `approvals.overdue_level`:

```json
{
  "event": "approval_overdue",
  "delivery_id": "dlv_apr_apr_123_l2",
  "approval": {
    "id": "apr_123", "label": "อนุมัติคำขอจัดซื้อ", "reason": "250,000 บาท",
    "choices": [{"id": "approve", "label": "อนุมัติ"}],
    "created_at": "2026-08-07T02:00:00Z",
    "age_hours": 130.5, "level": 2, "threshold_hours": 120
  },
  "run": {
    "id": "wfr_…", "node_key": "dept_head_approval",
    "workflow_definition_id": "wfd_…", "workflow_name": "อนุมัติคำขอจัดซื้อ"
  },
  "signed_at": "2026-08-12T12:30:00Z"
}
```

`POST /api/workflows/{workflow_id}/test-approval-webhook` ยิง event สังเคราะห์หนึ่งครั้งไปยัง URL
ที่ workflow นี้จะใช้จริง แล้วตอบ `{"test":{"ok":true,"status":204}}` หรือ
`{"test":{"ok":false,"reason":"…"}}` ด้วยถ้อยคำของ Atlas เอง มันไม่เขียนแถวใน delivery ledger —
ledger จะได้ยังตอบคำถาม "การเตือนจริงส่งออกไปหรือยัง" ได้ตรง ๆ — และ body มี `test: true` เพื่อให้
ผู้รับเลือกที่จะไม่ปลุกใครได้ มีแค่กรณีที่ยังไม่ได้ตั้ง URL เท่านั้นที่เป็น 400 ส่วนความล้มเหลวอื่นทั้งหมด — รวมถึงไม่มี
`ATLAS_SECRET_KEY` และ host ที่ไม่อยู่ใน allowlist — เป็น 200 พร้อม `ok: false` และเหตุผล
ทุกครั้งที่มีผลการทดสอบ ระบบเขียน audit row `workflow.approval_webhook_tested` หนึ่งแถว
โดยระบุผู้เรียกและผลแบบ boolean ใน `details.ok`

มีตัวอย่าง receiver ที่รันได้จริงอยู่ที่ `poc/approval_reminder_receiver.py` (Python stdlib)
ครอบทั้งการตรวจลายเซ็น การกัน delivery ซ้ำ และการ routing — แนะนำให้เริ่มจากไฟล์นั้นแทนการอ่าน
คำอธิบายอย่างเดียว เพราะการคำนวณลายเซ็นจาก JSON ที่ serialize ใหม่แทน raw bytes ของ request คือ
ความผิดพลาดเดียวที่ทำให้การเตือนทุกครั้งล้มเหลวแบบเงียบ ๆ

body ตั้งใจให้ครบในตัวเอง — ผู้รับเขียนข้อความหาคนได้จากข้อมูลนี้โดยไม่ต้องเรียกกลับมาถาม
Atlas ซึ่งเป็นเหตุผลที่ทำให้ไม่ต้องมี read credential อายุยาวไปวางบนเครื่อง worker
Atlas บอกแค่ข้อเท็จจริงและหยุดแค่นั้น: **ใคร**ควรถูกแจ้งที่ `level` 2 แทน 1 คือเรื่อง
routing ซึ่งต้องใช้ผังองค์กรที่ Atlas ไม่มี และ "2 วันทำการ" คือปฏิทิน ไม่ใช่จำนวนชั่วโมง
เกณฑ์เป็นชั่วโมงตามเวลาจริง ให้ตั้งเผื่อวันหยุด (เช่น `72,168`) แล้วให้ผู้รับตัดสินจังหวะ
ส่งจริงเอง

### สัญญา approval_overdue รุ่น 1 (contract v1)

body ด้านบนคือสัญญาที่ประกาศแล้ว ไม่ใช่รายละเอียดภายในของระบบ receiver ที่เขียนวันนี้
จะยังทำงานได้ต่อไป เพราะ v1 สัญญาไว้ว่า:

- **รายการ field ตรึงไว้ที่ v1**: `event`, `delivery_id`,
  `approval{id, label, reason, choices, created_at, age_hours, level, threshold_hours}`,
  `run{id, node_key, workflow_definition_id, workflow_name}`, `signed_at` — และ
  `test: true` เฉพาะการยิงทดสอบสังเคราะห์เท่านั้น
- **การเปลี่ยนแปลงเป็นแบบเพิ่มเท่านั้น (additive-only)** field ใหม่อาจปรากฏได้ทุกระดับ
  แต่ field เดิมจะไม่เปลี่ยนชื่อ ชนิด หรือความหมาย — parse เฉพาะที่รู้จัก และข้ามที่ไม่รู้จัก
- **breaking change จะมาเป็น event ชื่อใหม่** — `approval_overdue.v2` บนช่องทางที่
  เซ็นแบบเดียวกัน — ไม่ใช่การแก้ v1 และตั้งใจไม่ใส่ version field ใน payload:
  ชื่อ `event` นั่นแหละคือ version ตัว receiver v1 ที่แยกงานด้วย `event` แล้วข้าม
  event ที่ไม่รู้จัก (ดู [input-adapter-contract.md](input-adapter-contract.md) §7.1)
  จะไม่ถูกกระทบจาก v2 ในอนาคตโดยโครงสร้าง
- **กติกาฝั่ง wire เป็นส่วนหนึ่งของสัญญา**: ลายเซ็น HMAC-SHA256 ใน
  `X-Atlas-Signature: sha256=<hex>` คำนวณจาก bytes ที่ส่งจริงบน wire; ผู้รับตอบ 2xx
  ให้เร็วแล้วค่อยแจ้งเตือนทีหลัง; `delivery_id` (`dlv_apr_<approval_id>_l<level>`)
  คงที่ทุกครั้งที่ retry delivery เดิม ผู้รับจึง dedupe ด้วยค่านี้; Atlas retry สูงสุด
  `ATLAS_OUTBOUND_MAX_ATTEMPTS` ครั้งแล้ว dead-letter เป็น `failed`; ส่วน routing
  เป็นงานของผู้รับเสมอ

คำประกาศเดียวกันในรูปแบบ machine-readable — schema ชื่อ `ApprovalOverdueEvent`
พร้อมตัวอย่าง — อยู่ใต้ `webhooks:` ใน [openapi.yaml](openapi.yaml)

### สัญญา approval_unstaffed รุ่น 1 (contract v1)

Restricted approval ใหม่ที่ไม่มีบัญชีที่มีสิทธิ์จะคงสถานะ pending และพัก run ที่
`waiting_for_human` Atlas บันทึก audit `approval.unstaffed` โดยใช้ approval ID
เป็นคีย์ และบันทึก run event `approval_unstaffed` ทั้งสองรายการมี
`{approval_id, run_id, node_key, cause, reason}` admin ที่มีสิทธิ์สามารถ override ได้
หรือ operator ที่มีสิทธิ์สามารถยกเลิก run ได้

เมื่อมี outbound service และกำหนด URL ระบบสร้าง delivery หนึ่งรายการใน
transaction เดียวกับการพัก run และส่งทันที ระบบเลือก `policy.approval_webhook_url`
จาก definition ปัจจุบันก่อน `ATLAS_APPROVAL_WEBHOOK_URL` และเก็บ URL ที่เลือกไว้
ใช้เมื่อ retry ระบบใช้ outbound allowlist และการตรึงปลายทางหลัง resolve ตามกฎเดิม
หาก URL ถูกบล็อก ledger จะมีรายการสถานะ `blocked` เมื่อไม่มี URL หรือ outbound
service สัญญาณนี้จะปรากฏเฉพาะใน audit และ run event การแจ้งเตือนนี้ไม่ต้องรอ
ถึงเกณฑ์เวลาและไม่นับเป็นระดับของ overdue reminder ส่วน webhook test ยังส่ง
probe `approval_overdue`

Body รุ่น 1 ที่ลงลายเซ็นมี `event: "approval_unstaffed"`, `delivery_id`,
`signed_at`, `cause`, `reason`, `approval: {id, label, reason, created_at}`
และ `run: {id, node_key, workflow_definition_id, workflow_name}`
เมื่อ selector ถูกต้องแต่ไม่เหลือบัญชีหลังตัดผู้ขอออก ค่า `cause` คือ
`empty_eligible_set` และ `reason` ระดับบนเป็น null หาก selector ที่บันทึกไว้
ผิดโครงสร้าง ค่า `cause` คือ `invalid_gate_approvers` และ `reason` คือ
`invalid_shape` หรือ `role_cannot_decide` ตามลำดับเดียวกับการตรวจ selector
หาก object ระบุ boolean `exclude_requester: true` จะยังตัดผู้ขอออก
ส่วน `approval.reason` เป็นข้อความที่ผู้สร้าง gate ระบุ ใน event ไม่มีค่า selector,
ID บัญชีหรือรายชื่อผู้มีสิทธิ์ เหตุผล override, credential, ข้อมูลผู้รับ, run input,
artifact หรือ callback URL

กฎการลงลายเซ็นบน bytes ที่ส่ง การตอบรับโดยเร็ว และจำนวน retry สูงสุด ใช้กฎเดียวกับ
reminder ผู้รับใช้ ID คงที่ `dlv_apr_<approval_id>_unstaffed` เพื่อ deduplicate
ระหว่างการ retry แบบอัตโนมัติและแบบสั่งเอง ใช้ `event` แยกจาก reminder และ
run completion รุ่น 1 อนุญาตให้เพิ่มฟิลด์ หากมีการเปลี่ยนที่ไม่เข้ากันจะใช้ชื่อ event
ใหม่ เช่น `approval_unstaffed.v2` receiver ที่ยังไม่ได้อัปเดตจะตอบ HTTP 204
และทิ้ง event ส่วน Atlas Notify ที่อัปเดตแล้วใช้ routing target และ fallback
เดียวกับ reminder ระดับ 1 ดู schema `ApprovalUnstaffedEvent` ที่อ้างจาก `webhooks:`
ใน [openapi.yaml](openapi.yaml) ส่วน delivery API แสดง event payload ที่เก็บไว้
โดยระบบเพิ่มฟิลด์สำหรับการส่งเมื่อ dispatch

## 15. OpenAPI 3.1

[openapi.yaml](openapi.yaml) ระบุ 65 paths และ 85 operations พร้อม security schemes,
parameters, request bodies, response wrappers และ schema references ใช้กับ Swagger UI,
Redoc, code generator หรือ contract tests ได้

Workflow/trigger schemas ใน OpenAPI ใช้ canonical client shape ซึ่งเข้มกว่า backend บางจุด
backend อาจเติม default ให้ field ที่ omit แต่ client ใหม่ควรส่งรูป canonical เพื่อให้
validation และ round-trip เสถียร

การใช้ OpenAPI ไม่แทน semantic validation ของ workflow เช่น duplicate node ID, cycle guard,
manager/human edge coupling, quorum และ live worker/workspace references ดู
[Visual Workflow Builder Specification](workflow-visual-builder-spec-th.md)

## 16. Checklist สำหรับ API client

- ตั้ง timeout สำหรับ JSON request แต่ไม่ใช้ timeout สั้นกับ SSE
- เก็บ `last_seq` ของ SSE และ reconnect ด้วย `after`
- ตรวจ HTTP status ก่อนอ่าน success shape
- อย่า log Authorization/query token หรือ worker token
- retry POST อย่างระวังเพราะไม่มี idempotency ทั่วไป
- ใช้ trigger `dedupe_key` เมื่อ event ภายนอกอาจ retry
- treat cancel/recovery เป็น side-effect-sensitive operation
- validate workflow/trigger ด้วย schema และให้ server validate ซ้ำ
- อย่าสมมติว่าการ upload file ทำให้ worker อ่านไฟล์ได้
