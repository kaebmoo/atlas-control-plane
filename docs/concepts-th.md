# Atlas — นิยามและเอกสารอ้างอิง

[English](concepts-en.md) · **ภาษาไทย**

เอกสารนี้เป็นจุดอ้างอิงเดียวสำหรับนิยามทุกตัวที่ระบบ Atlas ใช้จริง ค่าที่แสดง
(ชนิด node, mode, condition, kind, policy, state) คือค่าตรงตัวที่ API รับและ engine
ตรวจสอบ ทุกค่าดึงมาจากซอร์สโค้ดจริง ไม่ใช่การคาดเดา

> ดูเพิ่ม: [ตัวอย่าง Workflow](workflow-examples.md) ·
> [Architecture](architecture.md) · [คู่มือเว็บ (ไทย)](guides/web-user-guide-th.md)

## สารบัญ

1. [วัตถุหลัก](#1-วัตถุหลัก)
2. [ลำดับการ route](#2-ลำดับการ-route)
3. [สถานะ job](#3-สถานะ-job)
4. [สถานะ workflow run](#4-สถานะ-workflow-run)
5. [ชนิด node](#5-ชนิด-node)
6. [โหมด join](#6-โหมด-join)
7. [เงื่อนไข edge](#7-เงื่อนไข-edge)
8. [ตัวแปรใน prompt](#8-ตัวแปรใน-prompt)
8a. [สัญญา input ของ workflow](#8a-สัญญา-input-ของ-workflow)
9. [ชนิด artifact](#9-ชนิด-artifact)
10. [นโยบายและ guard](#10-นโยบายและ-guard)
11. [การตัดสินใจของ manager](#11-การตัดสินใจของ-manager-manager_decision_v1)
12. [ทริกเกอร์](#12-ทริกเกอร์)
13. [การตัดสินใจและการอนุมัติโดยผู้ใช้](#13-การตัดสินใจและการอนุมัติโดยผู้ใช้)
14. [Usage metering](#14-usage-metering)
15. [Fleet, packs, BYOK และ health](#15-fleet-packs-byok-และ-health)
16. [Audit chain](#16-audit-chain)
17. [Worker ที่ต้องผ่าน gate](#17-worker-ที่ต้องผ่าน-gate)

---

## 1. วัตถุหลัก

Atlas เป็น control plane ส่วน thClaws worker เป็นตัวทำงานจริง ด้านล่างคือเรกคอร์ดที่
Atlas เก็บใน SQLite

| วัตถุ | ความหมาย |
| --- | --- |
| **worker** | thClaws API หนึ่ง endpoint ต่อหนึ่งเครื่อง/รันไทม์ |
| **workspace** | directory ของโปรเจกต์จริงที่ผูกกับ worker |
| **conversation** | ตัวระบุบทสนทนาในระดับ Atlas |
| **session binding** | จับคู่ conversation ของ Atlas กับ `session_id` ของ thClaws |
| **job** | การรันหนึ่งครั้งที่ถูก route ไปยัง worker |
| **job event** | event แบบเขียนต่อท้าย เก็บจากสตรีม SSE ของ worker |
| **workflow definition** | graph + policy JSON ที่มีเวอร์ชัน |
| **workflow run** | การรัน definition หนึ่งครั้ง |
| **workflow node / edge** | สถานะรันไทม์ของ node และ edge ในกราฟ |
| **workflow event** | ไทม์ไลน์ lifecycle ของ run แบบเขียนต่อท้าย |
| **artifact** | ข้อมูลผลลัพธ์แบบมี kind บนกระดาน (blackboard) ของ workflow |
| **trigger / trigger event** | แหล่ง automation และประวัติการ dedupe/รัน |
| **audit log** | บันทึก action ของผู้ใช้และระบบ |
| **usage event** | raw usage แบบ idempotent สำหรับ terminal job หรือ workflow run หนึ่งรายการ |

### บัญชีและการเข้าถึงผ่าน loopback

Atlas ตรวจ bearer ที่เลือกเทียบกับ `ATLAS_API_TOKEN` ก่อนตรวจ token รายบัญชี
หากตรงกับ legacy token จะใช้ `legacy` ซึ่งมีสิทธิ์ admin และไม่มี account ID
bearer รายบัญชีที่ถูกต้องใช้ role ปัจจุบันของบัญชี แม้เรียกผ่าน loopback
role `approver` มีสิทธิ์ `read` สำหรับทรัพยากรทั่วไปทั้ง instance และ
`approvals.decide` โดยไม่มีสิทธิ์สั่งงานหรือจัดการ workflow

ตาม N1 หากตั้ง `ATLAS_LOOPBACK_NO_AUTH=true` จะมีผลเฉพาะ socket peer
`127.0.0.1` และ `::1` เฉพาะคำขอที่ไม่มี `Authorization` จึงใช้ `local`
ซึ่งมีสิทธิ์ admin และไม่มี account ID แม้จะส่ง query token มาด้วย header ที่ว่าง
ใช้ scheme อื่น ผิดรูปแบบ ส่งซ้ำ หรือยืนยันตัวตนไม่ผ่านด้วยเหตุอื่น ได้รับ HTTP 401
ระบบยังตรวจ RBAC หลังยืนยันตัวตน เมื่อ bypass ไม่มีผล ระบบให้
`Bearer ` ที่ไม่ว่างใน header มาก่อน query token ตัวแรกที่ parse ได้ โดยใช้
query token ได้เฉพาะคำขอ GET ที่ path ลงท้ายด้วย `/events`
ตาม D2 credential ที่เปรียบเทียบไม่ได้ เช่น bearer หรือ query token ที่ถูกเลือก
และมีอักขระนอก ASCII ได้รับ HTTP 401 `{"error":"unauthorized"}` ในทุกโหมด

ค่าเริ่มต้นของ bypass คือปิด หากเปิด bypass และใช้ CORS ค่าเริ่มต้นแบบ wildcard
หน้าเว็บใน browser ของผู้พัฒนาสามารถส่งคำขอ admin โดยไม่มี header ได้
`local` สามารถสร้างบัญชี admin จริงและใช้เพื่อ override restricted gate ตามกฎที่กำหนด
การรับประกันสิทธิ์ตัดสิน restricted approval ใน production อยู่ภายใต้เงื่อนไขว่าปิด
bypass รวมถึงเมื่อวางหลัง proxy หรือ BFF บนเครื่องเดียวกัน

---

## 2. ลำดับการ route

เมื่อมีการส่ง job, Atlas เลือก worker/workspace ตามลำดับนี้ กฎข้อแรกที่ตอบได้คือผู้ชนะ

1. ระบุ `workspace_id` ตรง ๆ
2. ระบุ `worker_id` ตรง ๆ
3. ใช้ session binding ของ conversation เดิม
4. route อัตโนมัติจากสถานะ online, workspace key, company, tags และคำใบ้ใน prompt (ถ้าระบุ
   `role` มาด้วย จะเป็น hard filter ที่กรองก่อน: ถ้าไม่มี candidate ตัวไหนประกาศ role นั้น
   request จะล้มเหลว แทนที่จะ fallback ไป worker อันดับรองลงมา)

ดู flowchart ได้ใน [คู่มือเว็บ §4](guides/web-user-guide-th.md#4-command-ส่งงานเดี่ยวและ-handoff)

---

## 3. สถานะ job

| สถานะ | ความหมาย |
| --- | --- |
| `queued` | รอเริ่ม |
| `running` | worker กำลังทำงาน |
| `cancel_requested` | Atlas รับคำขอยกเลิกแล้ว |
| `succeeded` | สำเร็จ |
| `failed` | ล้มเหลว; ดู event/error |
| `cancelled` | ยกเลิกแล้ว |

การยกเลิกเป็น best effort: job จะเป็น `cancel_requested` ก่อน และ worker อาจทำ
side effect ไปแล้ว

Job รันได้สองโหมด โหมด default คือ `stream` ซึ่งถือ SSE connection กับ worker
ตลอดการรัน ส่วนโหมด opt-in `execution: "callback"` (ตั้งได้ต่อ job หรือ ต่อ
worker node ใน workflow) เป็นแบบ fire-and-forget: job ค้างสถานะ `running`
ระหว่างที่ worker ทำงานโดยไม่ผูกกับ connection ของ Atlas แล้ว worker ค่อยส่งผลลัพธ์
terminal กลับมาที่ callback endpoint ที่มี signed token กำกับ ถ้า callback
ไม่กลับมา reaper จะตัด job เป็น failed หลัง `ATLAS_CALLBACK_TIMEOUT_SECONDS`
การ restart Atlas จะ**ไม่**ล้ม job ที่รอ callback — งานยังรันอยู่บน worker จริง
และปิดได้ด้วย callback ที่มาช้า (หรือ reaper) — ต่างจาก job แบบ stream ที่
connection ขาดไปพร้อม restart ส่วน workflow run ที่ถูกขัดจังหวะระหว่างรัน node
จะเปลี่ยนเป็น `recovery_required` รวมถึง run ที่ pause ไว้ รายการ recovery จะติดธง
`callback_pending` ให้ job ของ node และผลของ job ยังมาลงที่ job row ตามปกติ
รายละเอียด: [API reference §6](specs/api-reference-th.md)

---

## 4. สถานะ workflow run

| สถานะ | ความหมาย |
| --- | --- |
| `running` | กำลังรัน node |
| `paused` | ผู้ใช้สั่ง pause หรือสร้าง run แบบ hold หลังเริ่มระบบใหม่ run จะยังอยู่ในสถานะนี้หากไม่มีการรัน worker หรือ manager node ที่ถูกขัดจังหวะ |
| `waiting_for_human` | หยุดรอการตัดสินใจจากผู้ใช้ที่ `human_gate` |
| `recovery_required` | ต้องอนุญาตให้ retry อย่างชัดเจนหลังเริ่มระบบใหม่ รวมถึงกรณี run ที่ pause ไว้ขณะ worker หรือ manager node ยังทำงานค้าง |
| `succeeded` | node ที่ไปถึงได้เสร็จทั้งหมด |
| `failed` | node ล้มเหลวหรือ guard ทำงาน |
| `cancelled` | ผู้ใช้ยกเลิก |

หลังเริ่มระบบใหม่ ใช้ **Retry interrupted** เพื่ออนุญาตให้สร้าง job ใหม่สำหรับ worker
หรือ manager node ที่ถูกขัดจังหวะหลังตรวจความเสี่ยงที่ side effect จะเกิดซ้ำแล้ว
แม้ job จบแล้ว หาก node ยังไม่เสร็จใน workflow และ attempt ยังอยู่ในสถานะ `running`
ก็ถือว่าถูกขัดจังหวะ Atlas บันทึก attempt ที่สำเร็จ เส้นทางขาออก event และคิวที่อัปเดต
ในธุรกรรมเดียวกัน run ที่ pause ไว้และไม่มี attempt ที่ถูกขัดจังหวะจะยังคงอยู่ในสถานะเดิม
และเมื่อ resume จะทำงานต่อจากคิวที่บันทึกไว้
ดู diagram lifecycle ได้ใน
[คู่มือเว็บ §7](guides/web-user-guide-th.md#7-monitor-ติดตาม-workflow)

---

## 5. ชนิด node

ทุก node มี `id` และ `type` เฉพาะ `worker` และ `manager` ที่สร้าง job บน thClaws และ
ใช้ budget ส่วน `join` และ `human_gate` ทำงานในชั้น control plane เท่านั้น

### `worker`

สร้าง job บน thClaws worker

| ฟิลด์ | ความหมาย |
| --- | --- |
| `role` | role สำหรับ route เช่น `reporter` |
| `worker_id` / `workspace_id` | ระบุ worker/workspace ตรง ๆ |
| `prompt` | งานที่สั่ง; ใช้ตัวแปร prompt ได้ |
| `outputs` | คีย์ artifact ที่ node นี้เขียน |
| `output_format` | `json` จะ parse คำตอบเป็น JSON (parse ไม่ได้ = node fail) |
| `collect_files` | รายการ glob ของไฟล์ (relative path) ที่จะเก็บจาก worker เป็น artifact ชนิด `file_ref` หลัง job สำเร็จ (T9a; ดู [API reference](specs/api-reference-th.md)) |
| `collect_required` | `true` = ถ้า `collect_files` ที่ประกาศไว้ไม่ได้ artifact เลย (เก็บล้มเหลวหรือไม่ match) ให้ **node** fail; ค่าเริ่มต้น `false` เพราะการเก็บไฟล์แยก failure ออกจากงานหลัก node จึงยังสำเร็จได้แม้ไม่มีไฟล์ ใช้ได้เฉพาะเมื่อประกาศ `collect_files` ด้วย และไม่ว่ากรณีใด **job** ยังคง succeeded |
| `budget_units` | ต้นทุนเทียบ `max_budget_units` (ค่าเริ่มต้น `1`) |

คำตอบถูกเก็บไว้ที่คีย์ `outputs` **ตัวแรก** (เป็น JSON ที่ parse แล้วถ้าตั้ง
`output_format: json`)

### `manager`

เสนอ node ถัดไปภายใต้ข้อจำกัด; Atlas ตรวจสอบและตัดสิน

| ฟิลด์ | ความหมาย |
| --- | --- |
| `worker_id` | worker ที่รัน manager |
| `schema` | สัญญา output — `manager_decision_v1` |
| `prompt` / `budget_units` | เหมือน node แบบ worker |

ดู [§11](#11-การตัดสินใจของ-manager-manager_decision_v1)

### `join`

รวม branch ที่แตกออก ไม่สร้าง job มี `mode` (ดู [§6](#6-โหมด-join)) และถ้าเป็น quorum
ต้องมี `quorum` (จำนวนเต็ม) edge ขาเข้าซ้ำนับ upstream เพียงครั้งเดียว

### `human_gate`

จุดที่ workflow หยุดรอการตัดสินใจจากผู้ใช้ เช่น อนุมัติ ปฏิเสธ หรือเลือกขั้นตอนถัดไป
โดยไม่สร้าง job

| ฟิลด์ | ความหมาย |
| --- | --- |
| `label` | ข้อความที่แสดงให้ผู้ใช้ |
| `reason` | เหตุผลที่ต้องอนุมัติ |
| `choices` | สำหรับจุดตัดสินใจแบบมีตัวเลือก: รายการ `{id, label}` |
| `approvers` | ตัวเลือก username และ role รวมถึงการตัดผู้ขอออก สำหรับกำหนด restricted gate |

ดู [§13](#13-การตัดสินใจและการอนุมัติโดยผู้ใช้)

---

## 6. โหมด join

join จะไปต่อ downstream เมื่อ branch ขาเข้าครบตามโหมด และ downstream ถูก schedule
เพียงครั้งเดียว

| โหมด | พร้อมเมื่อ… |
| --- | --- |
| `all` *(ค่าเริ่มต้น)* | upstream ที่ประกาศไว้ **ทุกตัว** complete |
| `any` | upstream **อย่างน้อยหนึ่งตัว** complete |
| `quorum` | จำนวน upstream ที่ complete **≥ `quorum`** |

โหมด `any` และ `quorum`: branch ที่เหลือยังรันต่อ แต่ join และ downstream ไม่ถูก
schedule ซ้ำ node ที่ fail จะไม่เดินผ่าน edge ขาออกของตัวเอง

---

## 7. เงื่อนไข edge

ทุก edge มี `condition` ถ้าไม่ใส่จะเป็น `always` **เงื่อนไขเป็นอิสระต่อกัน** — สอง edge
ที่ออกจาก node เดียวกันคือ OR ไม่ใช่ AND ไม่มี expression engine มีแค่หกชนิดนี้

| ชนิด | ตรงเมื่อ… | ฟิลด์ที่ต้องมี |
| --- | --- | --- |
| `always` | ตรงเสมอ | — |
| `artifact_equals` | `artifact[path]` **เท่ากับ** `value` | `artifact`, `value` (`path` ไม่บังคับ) |
| `artifact_in` | `artifact[path]` **อยู่ใน** `values[]` | `artifact`, `values` (`path` ไม่บังคับ) |
| `manager_selected` | manager เลือก `target` | `target` (node id) |
| `human_selected` | คนเลือก `choice` | `choice` (string) |
| `max_iterations_below` | `node` ถูกรัน **น้อยกว่า** `max` ครั้ง | `node` (node id), `max` (จำนวนเต็มบวก) |

`path` เดินเข้า JSON ของ artifact แบบ dot-path เช่น `verdict` หรือ `items.0.id`
สำหรับ list

`max_iterations_below` อ่านจำนวนครั้งที่ node ถูกรัน ใช้ทำลูปแบบมีขอบเขต อย่าสับสนกับ
`max_iterations` ที่เป็น guard ระดับ policy ([§10](#10-นโยบายและ-guard))

edge ยังใส่ `push_files` ได้: รายการ glob ของ artifact key ที่ส่งไฟล์ที่เก็บไว้แล้ว
(`collect_files`, [§5](#5-ชนิด-node)) ให้ worker ปลายทางก่อน job ถัดไปเริ่ม ต้องเปิด
`policy.file_handoff` ก่อน ([§10](#10-นโยบายและ-guard)); ดู
[API reference](specs/api-reference-th.md) (T9b)

---

## 8. ตัวแปรใน prompt

prompt ของ worker/manager แทนค่า `{...}` จากหลายราก:

| ตัวแปร | แหล่งข้อมูล |
| --- | --- |
| `{input.X}` | JSON ของ run input |
| `{artifact.KEY}` | เนื้อหา artifact ตามคีย์ |
| `{run.KEY}` *(ขั้นสูง)* | ข้อมูล metadata ของ run |
| `{node.KEY}` *(ขั้นสูง)* | field ของ node ปัจจุบันเอง |

- dot-path เข้า JSON ซ้อนได้ เช่น `{artifact.fact_check.verdict}`
- ค่า dict/list จะถูกใส่เป็น JSON แบบกระชับ
- รากที่ไม่รู้จัก → `unknown prompt variable`; path ที่ไม่มี → `missing prompt variable`
- worker ปลายทางที่รับผ่าน edge `push_files` ([§7](#7-เงื่อนไข-edge)) ยังเห็นตัวแปรพิเศษ
  ที่ไม่มี dot คือ `{files_dir}` — ถูกแทนด้วย path ของไฟล์ที่ส่งมา หรือว่างถ้าไม่มีการ push

node แบบ `manager` ยังพิจารณาสถานะ run (`graph`, `current_node`, `artifacts`,
`counters`, `policy`) และต้องตอบเป็น JSON `manager_decision_v1`

---

## 8a. สัญญา input ของ workflow

workflow definition หนึ่งตัวประกาศ `interface` แบบไม่บังคับได้: คำอธิบายที่มี
เวอร์ชันและตรวจสอบได้ด้วยเครื่องของ business input ที่ run ต้องการ และ artifact
ที่ workflow อาจผลิตออกมา ถ้าไม่มี `interface` ผู้เรียก — หรือหน้าต่าง Test Run
ของ Flow Designer — ทำได้แค่ **เดา** สัญญานี้จากการไล่ดู `{input.*}` ใน prompt
ของ node ([§8](#8-ตัวแปรใน-prompt)) แต่ถ้ามี `interface` Atlas จะตรวจ input ของ
run ก่อนสร้าง job, event หรือ audit ใด ๆ `interface` เป็น optional และ
nullable: workflow ที่ไม่มี (ค่าเริ่มต้น) ยังทำงานเหมือนเดิมทุกประการ — ไม่มี
validation เพิ่ม ไม่มี cap ขนาดใหม่

`interface.input_schema` เป็น **profile ที่มีขอบเขตจำกัด** ไม่ใช่ JSON Schema
เต็มรูปแบบ: มีชุด keyword ที่เล็กลงโดยตั้งใจ (`type`, `properties`, `required`,
`additionalProperties`, `items`, `enum`, `const`, ขอบเขตความยาว/ค่า และ
annotation-only `title`/`description`) — พอสำหรับอธิบาย business object แบบ
แบนถึงซ้อนไม่ลึกมาก โดยไม่แบก attack surface ของ validator เต็มรูปแบบ (`$ref`,
regex `pattern`, schema composition) สิ่งที่อยู่นอก profile นี้จะถูก reject
ตอน save เสมอ ไม่มีการเพิกเฉยแบบเงียบ ๆ

สิ่งที่ถูกตรวจกับ `input_schema` คือ **business input** ของ run — input
ทั้งหมดลบด้วย reserved key ระดับบนสุดสองตัวเท่านั้นคือ `_meta` และ
`_trigger_chain` (ไม่ใช่ทุกคีย์ที่ขึ้นต้นด้วย underscore) นี่คือ convention
ของ reserved key แบบเดียวกับที่ Atlas ใช้กับ run input อยู่แล้วในที่อื่น:
worker อ่านเฉพาะ business field ตามปกติ ส่วน `_meta`/`_trigger_chain` เก็บ
ข้อมูล provenance/reply และ loop-guard ของ Atlas เอง และถูกบันทึกไว้กับ run
โดยไม่ถูกแตะต้อง

`interface.outputs[]` ระบุคีย์ artifact ที่ workflow อาจเขียน แต่ละตัวมี
`kind` เป็น `text` หรือ `json` — ใช้ศัพท์ [ชนิด artifact](#9-ชนิด-artifact)
ชุดเดียวกับที่อื่น เหมือน artifact ทั่วไป output ที่ประกาศไว้เป็น **แค่ความ
เป็นไปได้ ไม่ใช่การรับประกัน**: graph แตกสาขาได้ ดังนั้น run ที่สำเร็จไม่
จำเป็นต้องผลิตทุก output ที่ประกาศไว้ และทุก artifact — ไม่ว่าจะประกาศไว้
หรือไม่ — ยังไหลผ่าน polling และ webhook รูปแบบเดิมเหมือนเดิม `primary_output`
แบบไม่บังคับจะระบุคีย์ใน `outputs[]` หนึ่งตัวเป็น client hint เท่านั้น ไม่ใช่
execution dependency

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

สัญญาแบบเต็ม: [ADR 0002](adr/0002-workflow-interface-contract.md)
รายละเอียดระดับฟิลด์: [API reference §7](specs/api-reference-th.md)

---

## 9. ชนิด artifact

### จำแบบสั้นที่สุด

**Artifact คือผลลัพธ์ที่ตั้งชื่อและบันทึกไว้กับ workflow run เพื่อให้ขั้นตอนอื่นนำไปใช้ต่อ**

ตัวอย่าง: node `reporter` ตอบข้อความข่าวออกมา Atlas บันทึกข้อความนั้นเป็น artifact
ชื่อ `notes` จากนั้น node `writer` อ่านด้วย `{artifact.notes}` โดยไม่ต้องคัดลอก output
หรือส่ง log ทั้งก้อนด้วยมือ

```mermaid
flowchart LR
  input["Run input<br/>topic"] --> reporter["reporter node"]
  reporter --> notes["artifact: notes<br/>kind: text"]
  notes --> writer["writer node<br/>{artifact.notes}"]
  writer --> script["artifact: script<br/>kind: text"]
```

คำที่คล้ายกันแต่ไม่ใช่สิ่งเดียวกัน:

| สิ่งนี้ | คืออะไร | ใช้ซ้ำใน node ถัดไปอย่างไร |
| --- | --- | --- |
| **Run input** | ข้อมูลที่ส่งเข้าตอนเริ่ม run เช่น `{"topic":"AI"}` | `{input.topic}` |
| **Job output** | คำตอบดิบของ worker หนึ่ง job และข้อความที่เห็นในหน้า Jobs | ยังไม่เป็น artifact ถ้า node ไม่ประกาศ `outputs` |
| **Artifact** | สำเนาผลลัพธ์ที่ตั้ง key และเก็บกับ run | `{artifact.KEY}` หรือ edge condition |
| **File artifact (`file_ref`)** | ตัวชี้ไปไฟล์ binary ที่ Atlas เก็บ | คนดาวน์โหลด หรือระบบภายนอกเรียก content API; worker ไม่ได้อ่านอัตโนมัติ |

artifact ใช้ร่วมกันเฉพาะ node ใน **run เดียวกัน** แต่ละชิ้นเก็บเป็น
`{key, kind, content, metadata}` — prompt (`{artifact.KEY}`), edge condition และ
trigger `artifact_created` อ่านข้อมูลนี้ได้ และหน้า **Monitor → Artifacts** ใช้ตรวจย้อนหลัง

artifact ยังใส่ป้ายชั้นความลับของข้อมูล (`public`, `internal`, `confidential`,
`secret`) แบบไม่บังคับได้ เก็บไว้ที่ `metadata.classification` — ดู
[API reference](specs/api-reference-th.md)

### Artifact เกิดจาก worker output อย่างไร

node ต้องประกาศ `outputs` อย่างน้อยหนึ่ง key:

```json
{
  "id": "reporter",
  "type": "worker",
  "prompt": "สรุปข่าวเรื่อง {input.topic}",
  "outputs": ["notes"]
}
```

เมื่อ job สำเร็จ Atlas จะนำ `assistant_text` ทั้งก้อนไปเก็บเป็น artifact `notes`
ชนิด `text` ถ้าไม่มี `outputs` งานยังสำเร็จได้ แต่จะไม่มี artifact จาก node นั้น

> Engine รุ่นปัจจุบันใช้ **key ตัวแรก** ใน `outputs` เท่านั้น ถ้าต้องการ JSON หลาย field
> ให้เก็บเป็น artifact `json` หนึ่งชิ้นแล้วอ่านด้วย dot-path

| kind | พฤติกรรม |
| --- | --- |
| `json` | **ถูก parse ตอนโหลด** — ใช้ dot-path ใน condition/prompt ได้ |
| `file_ref` | **ตัวชี้ไปไฟล์ที่อัปโหลด** (ไม่ใช่ตัวไฟล์) |
| `text` | string ล้วน; ค่าเริ่มต้นของ output |
| `markdown` | string ล้วน ติดป้ายว่า markdown |
| `summary` | string ล้วน ติดป้ายว่าบทสรุป |
| `decision` | string ล้วน ติดป้ายว่าการตัดสินใจ |

มีแค่สอง kind ที่เปลี่ยนพฤติกรรมของ engine: **`json`** (content ถูก `json.loads`
จึงใช้ `{artifact.fact_check.verdict}` และ condition แบบ `path` ได้) และ **`file_ref`**
(ไฟล์ binary ที่ Atlas เก็บและส่งให้เมื่อขอ) ส่วน `text`, `markdown`, `summary`,
`decision` เป็น **ป้ายเชิงความหมายเท่านั้น** — engine มองเป็น string ทั้งก้อน แต่ป้าย
ยังใช้เป็น filter ของ trigger `artifact_created` ได้

### การตั้ง kind

- **output ของ worker** เป็น `text` โดยปริยาย; ตั้ง `output_format: "json"` เพื่อ parse
  คำตอบทั้งก้อนและเก็บเป็น `json` (คำตอบต้องเป็น JSON ที่ถูกต้องล้วน ๆ มิฉะนั้น node fail)
- **สร้างเอง** — `POST /api/artifacts` ระบุ `kind` และ `content` ได้เลย
- **การอัปโหลดไฟล์** ได้ `file_ref` เสมอ (ดูด้านล่าง)

### การอัปโหลดไฟล์ (`file_ref`)

`POST /api/workflow-runs/{run_id}/files?key=...` (หรือ **Monitor → เลือก run →
Upload file**) แนบไฟล์ binary เข้ากับ run ที่มีอยู่ในรูป `file_ref` พร้อมบันทึก
filename, ขนาด, SHA-256 ดาวน์โหลดด้วย `GET /api/artifacts/{id}/content` ดีฟอลต์ 10 MiB
(`ATLAS_MAX_UPLOAD_BYTES`)

> **สำคัญ:** worker จะ **ไม่** อ่านไฟล์ที่อัปโหลดให้อัตโนมัติ — `{artifact.KEY}` ของ
> `file_ref` ได้แค่ตัวชี้ ไม่ใช่เนื้อไฟล์ การอัปโหลดมีไว้ให้ **คน** (ผู้ตรวจสอบดาวน์โหลดดู
> ตอน workflow หยุดที่ `human_gate`) หรือ **ระบบภายนอก** ที่เรียก content API เอง
> โดยมี hash ผูกไฟล์กับ run ไว้ตรวจสอบ

สิ่งที่ Upload/Download ทำจริง:

1. **Upload** คัดลอกไฟล์จาก browser ไปเก็บในพื้นที่ upload ของ Atlas แล้วสร้าง
   `file_ref` ผูกกับ run ที่เลือก; ไม่ได้คัดลอกไฟล์เข้า workspace ของ worker
2. **File key** เช่น `contract` หรือ `evidence` คือชื่อที่ใช้หา artifact ใน run
3. **Download** ส่ง byte ของไฟล์ที่ Atlas เก็บกลับมา; ไม่ได้อ่านไฟล์อื่นจากเครื่อง worker

เหมาะกับการแนบสัญญาให้คนอนุมัติ, เก็บหลักฐาน/ไฟล์ผลลัพธ์เพื่อ audit หรือให้ระบบภายนอก
มารับไฟล์ ไม่เหมาะกับการอัปโหลด PDF แล้วคาดหวังให้ worker อ่านเอง หรือใช้แทน file manager
ทั่วไป

ถ้าต้องการส่งไฟล์ **เข้า** worker — รวมถึง worker ที่อยู่คนละเครื่อง — ให้ใช้เส้นทาง file
handoff แทน: `collect_files` ที่ node ต้นทางเก็บไฟล์ผลลัพธ์จริงเป็น artifact `file_ref`
แล้ว edge ที่มี `push_files` (ต้องตั้ง `policy.file_handoff: true`) อัปโหลดไฟล์เหล่านั้น
ไปยัง worker ปลายทาง โดย prompt ฝั่งปลายทางอ่านผ่าน `{files_dir}` ไฟล์ `file_ref` ที่
อัปโหลดเข้ามาเองก็ถูกเลือกด้วย `push_files` ได้เช่นกัน ดู
[Architecture — Cross-Machine Worker Handoff](architecture.md) และ
[API reference](specs/api-reference-th.md)

### ตัวอย่าง 1 — artifact `json` ใช้ตัดสินเส้นทาง

node `fact_checker` ตั้ง `output_format: "json"` แล้วตอบ `{"verdict":"approved"}`
Atlas เก็บเป็น artifact `json` ทำให้ edge ขาออกอ่าน field ด้วย `path` ได้:

```json
{"from":"fact_checker","to":"anchor","condition":{"type":"artifact_equals","artifact":"fact_check","path":"verdict","value":"approved"}}
```

ถ้าไม่ตั้ง `output_format: "json"` content จะเป็น string ทั้งก้อน และ `path: "verdict"`
จะ resolve ไม่ได้ ดู graph เต็ม:
[Fact Checker Approved Branch](workflow-examples.md#fact-checker-approved-branch)

### ตัวอย่าง 2 — อัปโหลด `file_ref` ให้คนรีวิว

run อนุมัติสัญญาหยุดที่จุดรอการตัดสินใจ (`human_gate`) มีคนอัปโหลดไฟล์สัญญา
ผู้ตรวจสอบดาวน์โหลดไปดูแล้วกดอนุมัติ — worker ไม่ได้อ่าน PDF เลย คนเป็นคนอ่าน

```bash
# 1) run รอการตัดสินใจจากผู้ใช้ (waiting_for_human)
curl -sS -X POST 'http://127.0.0.1:8787/api/workflow-runs/wfr_xxx/files?key=contract' \
  -H 'content-type: application/pdf' \
  -H 'x-filename: contract.pdf' \
  --data-binary @contract.pdf
# 2) รีวิวเวอร์ดาวน์โหลดไปอ่าน
curl -sS http://127.0.0.1:8787/api/artifacts/art_xxx/content -o contract.pdf
# 3) กด Approve ใน Monitor แล้ว run ไปต่อ
```

ไฟล์พร้อม SHA-256 ผูกกับ run ไว้ตรวจสอบย้อนหลัง

---

## 10. นโยบายและ guard

policy กำหนดขอบเขตของ run เมื่อ guard ทำงาน Atlas จะ pause หรือ fail แบบชัดเจน

| คีย์ | ความหมาย |
| --- | --- |
| `max_jobs` | จำนวน job สูงสุดต่อ run |
| `max_iterations` | จำนวนรอบรวมสูงสุด |
| `max_attempts_per_node` | จำนวนครั้งสูงสุดต่อ node |
| `max_minutes` | เวลารวมสูงสุด (นาที) **ไม่นับ** เวลาที่ run รอ approval ที่ยังค้าง — ทั้ง `human_gate` และการหยุดจาก `requires_human_after_iterations` run ที่รออยู่ไม่กิน compute เวลาคิดของคนจึงไม่ถูกหักจากโควตานี้ โดยนับเครดิตรายการต่อ approval จากตอนที่มันถูกสร้าง |
| `requires_human_after_iterations` | บังคับอนุมัติหนึ่งครั้งเมื่อ job เริ่มครบจำนวนนี้ |
| `max_budget_units` | budget รวม; เป็นหน่วยนามธรรม **ไม่ใช่** เงินหรือ token |
| `approval_webhook_url` | ปลายทางที่ส่งการเตือน approval ค้าง; override `ATLAS_APPROVAL_WEBHOOK_URL` และยังถูก outbound allowlist คุมอยู่ |
| `approval_overdue_hours` | ชั่วโมงเรียงจากน้อยไปมากที่จะเตือนเมื่อ approval ยังค้าง เช่น `[48, 120]`; แต่ละขั้นเตือนครั้งเดียว |
| `allowed_worker_ids` | allowlist ของ worker id |
| `allowed_workspace_ids` | allowlist ของ workspace id |
| `stop_on_first_failure` | หยุด run เมื่อ branch แรก fail; **ค่าเริ่มต้น `true`** |
| `file_handoff` | ต้องเปิดก่อน edge จะใส่ `push_files` ได้ ([§7](#7-เงื่อนไข-edge)); ค่าเริ่มต้นปิด |

ถ้า `stop_on_first_failure: false` branch อิสระยังรันต่อ แต่ run ยังจบเป็น `failed`
ถ้ามี node ใด fail แต่ละ node แบบ worker/manager ใช้ `budget_units` (ค่าเริ่มต้น `1`)
เทียบกับ `max_budget_units`

---

## 11. การตัดสินใจของ manager (`manager_decision_v1`)

node แบบ manager ต้องตอบเป็น JSON นี้เท่านั้น manager เป็นผู้เสนอ; Atlas ตรวจสอบ
(worker/workspace ที่อนุญาต, guard เรื่อง iteration/budget, artifact ที่ต้องมี,
ห้ามใช้ edge ต้องห้าม) แล้วจึงตัดสิน

| ฟิลด์ | ความหมาย |
| --- | --- |
| `stop` | `true` = จบ run; `next` ต้องว่าง |
| `reason` | เหตุผลของการตัดสินใจ |
| `next[]` | action ที่เลือก แต่ละตัว `{node, input_artifacts[], instructions}` |

เลือกได้เฉพาะ node ที่มี edge `manager_selected` ออกจาก manager เท่านั้น

```json
{
  "stop": false,
  "reason": "Research artifact is ready.",
  "next": [
    {"node": "writer", "input_artifacts": ["research"], "instructions": "Produce one concise draft."}
  ]
}
```

---

## 12. ทริกเกอร์

trigger ใช้เริ่ม workflow run ชนิด `manual`, `schedule`, `webhook` ยิงจากภายนอก ส่วน
internal event สามชนิดยิงโดย Atlas เท่านั้น Atlas กันการ self-trigger ที่ไม่มี guard
เพื่อไม่ให้เกิดลูปไม่รู้จบ

| ชนิด | ทำงานเมื่อ… | Config / filter |
| --- | --- | --- |
| `manual` | กด Fire เอง | `{}` |
| `schedule` | ทุก ๆ ช่วงเวลา หรือเวลา local รายวัน | `{"interval_minutes": N}` หรือ `{"daily_time": "HH:MM"}` |
| `webhook` | มี POST จากภายนอกเข้ามา | `{}`; ใช้ `dedupe_key` คงที่ต่อหนึ่ง event |
| `workflow_run_completed` | run อื่นจบ | filter: `source_workflow_definition_id`, `state` |
| `artifact_created` | มี artifact ถูกสร้าง | filter: `source_workflow_definition_id`, `key`, `kind` |
| `worker_status_changed` | worker เปลี่ยนสถานะ | filter: `worker_id`, `status` |

trigger event ไล่สถานะ `received` → `started` หรือ `ignored` (เช่น `dedupe_key` ซ้ำ)
หรือ `failed`

Trigger เก็บ account ID และ username ของผู้สร้าง ณ เวลาสร้าง run ใหม่ที่เริ่มจาก
trigger มีฟิลด์ `trigger` เพื่อยืนยันข้อมูลดังกล่าว ตาม
[มติข้อ 12 ใน ADR 0004](adr/0004-gate-required-workers.md#owner-decisions-2026-12-01)
การสั่ง fire trigger ผ่าน API ใช้ตัวตนของผู้สั่ง fire เป็นผู้ขอ ระบบจึงตัดบัญชีที่ยืนยันตัวตนนั้น
ออกจากผู้มีสิทธิ์ตัดสินเมื่อ gate กำหนดให้ตัดผู้ขอ ส่วน scheduler และ internal event ของ Atlas
ใช้ `system:trigger` จึงไม่มีบัญชีที่ต้องตัดออก ข้อมูลผู้สร้าง trigger ใช้ยืนยันที่มาเท่านั้น

ตัวอย่าง API อยู่ใน [ตัวอย่าง Workflow](workflow-examples.md)

---

## 13. การตัดสินใจและการอนุมัติโดยผู้ใช้

node `human_gate` คือจุดที่ workflow หยุดรอการตัดสินใจจากผู้ใช้ ทำให้ run เป็น
`waiting_for_human` และไม่สร้าง job ผู้ใช้ตัดสินใจได้ **ครั้งเดียว**

- **จุดอนุมัติแบบปกติ** → **Approve** (สถานะ `approved`, ไปต่อ) หรือ **Reject** (สถานะ
  `rejected`, run fail)
- **จุดตัดสินใจแบบมีตัวเลือก** → ปุ่มตามแต่ละ `choice`; id ที่เลือกจับคู่กับ edge `human_selected`
  พร้อมปุ่ม **Reject**
- policy `requires_human_after_iterations` เพิ่มจุดรออนุมัติหนึ่งครั้งหลัง job เริ่มครบจำนวน
  ที่กำหนด แยกจาก node `human_gate` ที่ประกาศไว้

สถานะ approval: `pending` → `approved` | `rejected` | `chosen` (จุดตัดสินใจแบบมีตัวเลือก;
id ที่เลือกเก็บไว้ที่ `selected_choice`) | `cancelled` (ตั้งให้ approval ที่ยังค้างสถานะ
`pending` ทุกตัวเมื่อ run ถูกยกเลิก)

หากละ `approvers` ระบบใช้สิทธิ์ตาม role แบบ legacy หากกำหนดไว้ ระบบจับคู่
`users` และ `roles` กับบัญชี active ที่มีสิทธิ์ตัดสิน แล้วบันทึก ID ต่อการเข้า gate
แต่ละครั้ง `exclude_requester: true` ตัดบัญชีที่ขอเริ่ม run โดยตรงผ่าน API หรือสั่ง
fire trigger ผ่าน API ออกจากผู้มีสิทธิ์ตัดสินและ override ระบบตรวจสถานะบัญชีและสิทธิ์
อีกครั้งเมื่อตัดสิน admin ที่
active แต่อยู่นอกกลุ่มสามารถ override โดยยืนยันอย่างชัดแจ้งและระบุเหตุผลที่ถูกต้อง
identity ที่ไม่มี account ID ตัดสิน legacy approval ได้ ผู้ใช้ role approver
ตัดสินผ่าน API และ admin ทำ override ผ่าน API จนถึง Flow Designer U1
ส่วน embedded console ยังให้ approver อ่านข้อมูลได้อย่างเดียว

หาก snapshot ว่าง รวมถึงกรณี selector ที่บันทึกไว้ผิดโครงสร้าง restricted approval
จะคงสถานะ pending เพื่อรอ override จากผู้มีสิทธิ์หรือการยกเลิก run ระบบบันทึก
audit และ run event เมื่อมี outbound service และกำหนด URL จะสร้าง alert
`approval_unstaffed` ที่ลงลายเซ็นทันที ผลการตัดสินแสดง account ID, username
ณ เวลาตัดสิน และวิธีตัดสินใน `decided_via` ส่วนเหตุผล override อยู่ใน audit เท่านั้น
ดูสัญญา selector ตัวกรองรายการ และการตัดสินใน
[API reference](specs/api-reference-th.md#10-approvals)

approval ที่ยัง `pending` จะถูกนับอายุ ทุกขั้นใน `policy.approval_overdue_hours` (หรือค่า
default ของ deployment `ATLAS_APPROVAL_OVERDUE_HOURS`) จะยิง webhook `approval_overdue` ที่
เซ็นแล้วขั้นละหนึ่งครั้ง ติดตามด้วย `overdue_level` บนแถว approval เพื่อไม่ให้ tick ถัดไปยิงซ้ำ
ตำแหน่งใน list คือระดับ escalation ที่ส่งไปกับ delivery และ Atlas บอกแค่ข้อเท็จจริง ไม่ได้เลือก
ผู้รับให้ — การเลือกว่าจะแจ้งใครต้องใช้ผังองค์กรที่ Atlas ไม่มี เวลาที่รอไม่ถูกหักจาก
`max_minutes` ของ run และ gate ยังรอได้ไม่จำกัด: การเตือนเป็นการตามคน ไม่ใช่การหมดอายุ gate

---

## 14. Usage metering

Atlas เขียน usage event `job` หนึ่งรายการต่อ terminal job และ `workflow_run`
หนึ่งรายการต่อ terminal workflow run คีย์ unique `job:<id>` / `run:<id>` ป้องกัน
การนับซ้ำจาก retry และ restart recovery

- จำนวน workflow-run event เป็น headline consumption measure
- จำนวน job, `budget_units`, wall seconds ของ run/job และ status เป็น raw measures
- `metadata.billable` เป็น true เฉพาะ workflow run ที่สำเร็จ
- `tokens_prompt`/`tokens_output` ต่อ job เก็บจาก `usage` event ของ worker
  (thClaws v0.85.0 ขึ้นไป) และรวมเข้ายอด period totals จะเป็น NULL สำหรับ worker
  ที่ไม่ส่ง usage; model/token มีไว้เพื่อ visibility เท่านั้นภายใต้ BYOK ไม่นำไปคิดเงิน
  (`byok_token_counts_billable` ยังเป็น false)
- metering error ถูก log หลัง persist outcome และไม่เปลี่ยนผลลัพธ์
- Atlas ส่งออก raw JSON/CSV หรือ signed offline JSON; Fleet/ระบบ NT ทำ
  aggregation, rating และ invoicing ภายหลัง

## 15. Fleet, packs, BYOK และ health

คอมโพเนนต์เหล่านี้อยู่ที่ขอบของ control plane แต่ละตัวมี spec ที่เป็นแหล่งอ้างอิงหลัก
ส่วนนี้คือนิยามสั้น ๆ หนึ่งย่อหน้า

- **Fleet** — คอมโพเนนต์แยกต่างหาก (`fleet/`) ที่มี SQLite registry ของตัวเอง ใช้
  provision, ตรวจ health และดึง usage จาก Atlas instance ผ่าน HTTP โดย Atlas core
  ไม่รู้จัก Fleet และไม่มี tenant logic
- **Instance-per-tenant (silo)** — แต่ละ tenant รัน Atlas instance + database ของตัวเอง
  instance *คือ* tenant ตารางใน core จึงไม่มี `tenant_id` ส่วน pooled tenancy ถูกเลื่อนไว้
  ดู [ADR 0001](adr/0001-multi-tenancy-silo-vs-pooled.md)
- **Solution pack** — bundle ของ workflow definition + trigger (และ role ที่ประกาศไว้)
  ที่เซ็นลายเซ็นและพกพาได้ import แบบ atomic ผ่าน engine validator จริง ดู
  [Solution Pack Format](specs/pack-format.md)
- **CDR export** — Fleet รวม `usage_events` ที่ดึงมาเป็น CDR CSV ราย tenant ราย period
  สำหรับการคิดเงินของ NT (export อย่างเดียว schema ยังเป็นข้อเสนอ) ดู
  [CDR Record Schema](specs/cdr-schema.md)
- **BYOK key injection** — helper แบบเขียนอย่างเดียวที่ติดตั้ง provider key ลง env/config
  ของ worker และ audit การกระทำ โดยไม่เก็บ ไม่ log และไม่คืนค่า key ดู
  [BYOK Key Injection](specs/byok-key-injection.md) และเอกสารความพร้อม
  [Managed Inference Gateway](specs/managed-inference.md)
- **Health (`/healthz`)** — endpoint liveness แบบไม่ต้อง auth คืนสถานะ + version ใช้โดย
  Fleet ในการ provision และติดตาม instance

## 16. Audit chain

Atlas เชื่อมแถว audit ตาม `id` จากน้อยไปมาก และคำนวณค่าแฮชใน transaction เดียวกับที่เพิ่มแถว
migration คำนวณค่าแฮชให้แถวเดิมตามลำดับเดียวกัน

`row_hash` คือค่าแฮช SHA-256 ในรูปเลขฐานสิบหกตัวพิมพ์เล็ก โดยคำนวณจาก `prev_hash` แบบ ASCII
ต่อด้วยไบต์ UTF-8 ของ JSON array แบบกระชับตามลำดับฟิลด์
`[id, action, actor, resource_type, resource_id, details, created_at]`
ใช้รูปแบบการเข้ารหัสของ Python `json.dumps(fields, ensure_ascii=True, separators=(",", ":"))`
แปลง ID จำนวนเต็มเป็นสตริงเลขฐานสิบ และเข้ารหัสฟิลด์อื่นเป็นสตริงตามที่จัดเก็บ
(SQL NULL เป็น JSON `null` ซึ่งต่างจาก `""`) สมาชิก `details` ใช้ TEXT เดิมที่จัดเก็บไว้
รวมช่องว่างและอักขระ escape ทั้งหมด `prev_hash` ของแถวแรกคือเลขศูนย์แบบ ASCII 64 ตัว

`GET /api/audit/verify` และ `python3 -m atlas.admin audit-verify` ตรวจความสอดคล้องของ chain
ในฐานข้อมูลและรายงาน head ปัจจุบัน คำสั่ง admin คืน exit code ที่ไม่ใช่ศูนย์เมื่อ chain ขาด
ไฟล์ export ที่ลงลายเซ็นเก็บ chain ที่ตรวจแล้วทั้งหมดตามลำดับ ID สตริง `details` ที่จัดเก็บ
และ ID กับแฮชของ head จาก snapshot เดียวกัน ตั้ง `ATLAS_SECRET_KEY` ใน environment
เพื่อลงลายเซ็นและตรวจสอบไฟล์ด้วย HMAC-SHA256

```bash
python3 -m atlas.usage audit-export audit.json
python3 -m atlas.usage audit-verify audit.json
```

ตัว chain ใช้แฮชแบบไม่มีคีย์ การเทียบกับ head ที่บันทึกไว้ก่อนหน้า ณ ID เดิม
ทำให้ตรวจพบการแก้ไข การลบ หรือการสลับลำดับของแถวที่ head นั้นครอบคลุม
ระบบตรวจไม่พบการตัดทิ้งหรือเขียนใหม่ในส่วนท้ายที่ไม่เคยมี head อ้างอิง
การบันทึก head นอกเครื่องเป็นงานในอนาคต [Threat model](specs/threat-model.md#audit-chain-integrity)

## 17. Worker ที่ต้องผ่าน gate

ผู้ดูแลที่มีสิทธิ์ admin กำหนด `gate_required: true` ให้รายการ worker ใน registry
เพื่อให้ Atlas ส่งไฟล์จาก workflow หรือส่ง job ไปยังรายการนั้นได้หลังจาก human gate
ที่ผ่านเกณฑ์อนุญาตให้ดำเนินการต่อ definition และ run เดิมยังใช้ graph เดิม
flag มีผลตั้งแต่การตรวจอนุญาตครั้งถัดไป รวมถึงใน run ที่เริ่มแล้ว การดำเนินการที่ผ่าน
การตรวจในขั้นหนึ่งแล้วสามารถดำเนินต่อจนจบขั้นนั้นได้

สำหรับ worker node หรือ manager node `W` node ก่อนหน้าโดยตรงทุกตัวต้องเป็น
`human_gate` ที่ผ่านเกณฑ์ (`G→W`) หรือ `W` ต้องมี edge ขาเข้าเพียงเส้นเดียวจาก
`all` join ที่มีเฉพาะ gate ที่ผ่านเกณฑ์เป็น node ก่อนหน้าโดยตรง (`G1,G2→J(all)→W`)
ทั้ง `W` และ join ที่ทำหน้าที่ guard ต้องมี edge ขาเข้าและต้องไม่เป็นจุดเริ่มต้นของ graph
Atlas พิจารณา edge ที่กำหนดไว้ทุกเส้น รวมถึง edge ที่มีเงื่อนไข gate ที่ผ่านเกณฑ์ต้องมี
selector ผู้อนุมัติที่ถูกต้องตาม G1 (การกำหนดผู้อนุมัติประจำ gate ตาม ADR 0003)
และระบุ `exclude_requester: true` ทั้ง legacy gate
และ approval ตาม policy iteration เพียงอย่างเดียวไม่ผ่านเกณฑ์ การอนุมัติหรือการเลือก
ตัวเลือกที่ตรงกับ edge ขาออกทำให้ workflow ดำเนินต่อได้ `all` join ต้องได้รับสัญญาณจาก
node ก่อนหน้าแต่ละตัว การปฏิเสธจะไม่ส่งงานต่อ

Atlas ตรวจปลายทางที่ระบุ worker โดยตรงหรือระบุผ่าน workspace ของ worker ขณะตรวจ
definition เมื่อรัน Atlas ผูกบริบทการอนุญาตกับ worker และ workspace ที่เลือก
และใช้ graph snapshot ของ run ตรวจ guard ก่อนส่งไฟล์ ขณะ submit job และก่อนส่ง
คำขอออกทั้งแบบ stream และ callback หลังจากรอ session lease การอนุญาตต้องอาศัย
snapshot ที่ใช้ได้และข้อมูลผู้ขอที่บันทึกไว้สำหรับ run หากอนุญาตให้ส่งไฟล์ก่อนเปิด flag
การส่งไฟล์อาจเสร็จสมบูรณ์
แม้ระบบจะปฏิเสธ job ในขั้น submit ภายหลัง การเลือกปลายทางตาม role หรือโดย manager
ใช้กฎเดียวกันขณะรัน หากปลายทางที่ได้รับเลือกเปิด flag และไม่มี guard ที่ผ่านเกณฑ์
ระบบจะปฏิเสธโดยไม่เลือก worker อื่นแทน ad-hoc job, handoff, route preview และ
การเรียก builder ไม่มีสิทธิ์ที่ได้จาก gate ของ workflow

ทุกขั้นที่ตรวจปลายทางที่เปิด flag เมื่อ guard ผ่านเกณฑ์แล้ว Atlas จะตรวจการดำเนินการซ้ำ
ในรอบการเข้า node เดิม หากมี attempt ก่อนหน้าที่เคยเข้าสถานะ `running` ระบบจะปฏิเสธ
แม้ไม่มี job ID
รวมถึง job ที่รอ callback และรอบที่ล้มเหลวหรือหมดเวลาขณะที่ run อยู่ในสถานะ paused
แล้ว resume โดยไม่เริ่มระบบใหม่ รอบที่ยังอยู่ในคิวและไม่มี attempt เดิมสามารถใช้ผลการอนุมัติ
เดิมได้ ภายใต้ข้อกำหนดการอนุญาตระหว่าง recovery ตามปกติ เมื่อ gate ที่ผ่านเกณฑ์อนุญาต
อีกครั้ง ระบบจึงจัดคิวรอบใหม่ได้ รวมถึงใน loop ที่มีขอบเขต หากต้องดำเนินงานที่ถูกปฏิเสธ
ซ้ำ ให้เริ่ม run ใหม่ที่มี guard สำหรับ smoke test ให้ใช้ workflow ที่มี guard
หรือปิด flag ผ่าน route สำหรับ admin ที่บันทึก audit การปิด flag มีผลกับการตรวจครั้งถัดไป
และไม่จัดคิว retry ให้อัตโนมัติ

ขอบเขตครอบคลุมการส่งไฟล์และ job ผ่าน Atlas ไปยังรายการใน registry ที่เปิด flag
ส่วนการเข้าถึง daemon โดยตรง รายการที่อ้าง daemon เดียวกันแต่ไม่ได้เปิด flag การ poll
การตรวจ sync การอนุมัติ tool รายครั้ง worker sandbox และการย้อนผลข้างเคียงอยู่นอกขอบเขต
admin สามารถปิด flag หรือลบรายการที่เข้าเงื่อนไขการลบได้ แม้กำหนดให้ตัดผู้ขอออก
การเริ่มจาก scheduler หรือ internal event ก็ไม่มีบัญชีที่ต้องตัดออก ผู้เรียกที่มีสิทธิ์
`workflows.run` ยังเพิ่ม artifact หรือไฟล์ให้ run ที่ยังไม่สิ้นสุดก่อนส่งงานได้
รวมถึงหลัง gate อนุญาต การอนุญาตจึงไม่รับรองข้อมูลที่ worker ได้รับ ดู
[ADR 0004](adr/0004-gate-required-workers.md)
