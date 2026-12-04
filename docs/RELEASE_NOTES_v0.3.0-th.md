# v0.3.0 — Provable Governance: Gate Approvers, Tamper-Evident Audit & Live Evidence

[English](RELEASE_NOTES_v0.3.0.md) · **ภาษาไทย**

Atlas เป็น HTTP control plane แบบ standalone (ใช้ Python standard library เท่านั้น) ที่ทำหน้าที่
ประสาน worker `thclaws --serve` หลายตัว โดย Atlas เป็นเจ้าของ
routing, workflow state, jobs, sessions, policy, audit, approvals, usage metering และ outbound
delivery ส่วน thClaws ยังคงเป็น worker runtime

release นี้เป็นตัวแรกนับจาก `v0.2.0` (2026-07-21) เป้าหมายคือทำให้สิ่งที่ Atlas อ้างเรื่องการกำกับ
(governance) พิสูจน์ได้จริง: ทุกข้ออ้างมี id, ระดับ และ check ที่ใช้พิสูจน์; audit log ตรวจจับการ
แก้ไขได้; human gate ระบุได้ว่าใครเป็นผู้อนุมัติ; worker ที่ถูกทำเครื่องหมายไว้เข้าถึงได้ผ่าน gate
แบบนั้นเท่านั้น; การกู้คืนหลัง restart รัดกุมขึ้น; และ proof harness บันทึกหลักฐานจากการรันจริง
ครั้งแรกแล้ว ตอนนี้ flow-designer เป็น GUI ของผลิตภัณฑ์เพียงตัวเดียว ต่างจาก v0.2.0 ตรงที่ release
นี้ **ไม่ได้เป็น additive ทั้งหมด** — ควรอ่านหมายเหตุการอัปเกรดก่อน

## หมายเหตุการอัปเกรดและพฤติกรรมที่เปลี่ยน

- **ข้อยกเว้นจากกฎ `/api/*` แบบ additive สองข้อที่เจ้าของระบบอนุมัติ** (G1, ADR 0003) ทั้งสองข้อ
  ใช้ body `{"error":"unauthorized"}` เดิม:
  - **N1 — `Authorization` ที่ไม่ผ่านบน loopback bypass (200 → 401)** เมื่อตั้ง
    `ATLAS_LOOPBACK_NO_AUTH=true` request ที่ส่ง header `Authorization` มาจะถูก authenticate จริง
    bearer ที่ถูกต้องได้บัญชีและ role ของตัวเอง ส่วน header ที่ไม่ผ่าน ไม่ว่าจะว่าง เป็น token เก่าที่
    ใช้ไม่ได้แล้ว ผิดรูปแบบ ไม่ใช่ Bearer หรือส่งซ้ำ จะได้ HTTP 401 แทนการรันในฐานะ admin `local`
    request ที่ไม่มี header นี้ยังใช้ `local` เหมือนเดิม
  - **D2 — credential ที่เปรียบเทียบไม่ได้ (500 → 401)** ในทุกโหมดของ bypass credential ที่
    เปรียบเทียบไม่ได้ ทั้ง bearer (เช่น token ที่มีอักขระนอก ASCII) และ query token ของ event stream
    ที่ถูกเลือกใช้ จะได้ HTTP 401 แทน 500 ส่วน response ด้าน auth อื่น ๆ เมื่อปิด bypass ไม่เปลี่ยน
- **requester ของการ fire trigger** (ADR 0004 decision 12 ซึ่งแก้ ADR 0003): run ที่เริ่มผ่าน
  `POST /api/workflow-triggers/{trigger_id}/fire` จะมีบัญชีที่สั่ง fire เป็น requester ดังนั้น
  `exclude_requester: true` จะกันคนที่สั่ง fire ออก ส่วนการ fire ตามตารางเวลาและจาก event ภายใน
  ยังเป็น `system:trigger`
- **สถานะ workflow กลายเป็น execution policy** บังคับที่ทุกทางที่เริ่ม run ด้วย guard ตัวเดียว
  (`ensure_workflow_runnable`): `draft` รันได้เฉพาะ test run ที่สั่งชัดเจน `active` รันได้ทั้ง test
  และ production ส่วน `disabled` รันไม่ได้เลย `POST /api/workflow-runs` รับ `execution_mode`
  (`test` | `production`) ถ้าไม่ส่งจะถือเป็น `production` caller รุ่นเก่าที่เจอ draft จึงถูกปฏิเสธ
  (fail closed) การปฏิเสธคืน `409 {"error": "workflow_not_runnable", "reason": …, "status": …}`
  และไม่สร้าง run ส่วนการ fire trigger จะบันทึกเป็น trigger event สถานะ `failed` ค่า `status` ถูก
  validate กับ `draft` / `active` / `disabled` และการเปลี่ยนสถานะถูก audit
  (`workflow_definition.status_change`)
- **อัปโหลดไฟล์เข้า run ที่จบแล้ว:** `POST /api/workflow-runs/{run_id}/files` คืน `409` แทน `201`
  เมื่อ run อยู่ในสถานะ `succeeded`, `failed` หรือ `cancelled` ส่วน run ที่ยังไม่จบยังรับไฟล์ได้ทุกสถานะ
- **dashboard ในตัวกลายเป็น ops console แบบเรียบง่าย** ส่วนการสร้าง workflow แบบเต็มอยู่ใน
  flow-designer
- **completion webhook ที่หายไปจะถูกส่งตอน start ครั้งแรก:** run ที่ completion delivery หายไปภายใต้
  การ reconcile แบบเดิมจะได้รับ webhook นั้นเมื่อ Atlas ที่อัปเกรดแล้ว start ครั้งแรก
- **Migration รันอัตโนมัติตอน start:** 015 (คอลัมน์ของ `workflow.interface` v1 เป็นค่าว่างได้
  definition และ run เดิมจึงทำงานเหมือนเดิม), 016 (backfill workflow รุ่นเก่าเป็น `active` โดยคง `disabled`
  ที่ตั้งไว้ชัดเจน และ audit เป็น `workflow_definition.status_backfill` เพื่อไม่ให้ workflow ที่มีอยู่
  หยุดรัน), 017 (`approvals.overdue_level`, `deliveries.payload`), 018 (hash chain ของ audit โดย
  backfill ให้ row ที่มีอยู่), 019 (gate approvers) และ 020 (`workers.gate_required`) ควร backup ก่อน
  (`scripts/backup.sh`)
- **environment variable ใหม่:** `ATLAS_APPROVAL_WEBHOOK_URL` และ `ATLAS_APPROVAL_OVERDUE_HOURS`
  ซึ่งเป็นค่าเริ่มต้นของ field ใน policy สำหรับการเตือน approval

**Changelog ฉบับเต็ม:** https://github.com/kaebmoo/atlas-control-plane/compare/v0.2.0...v0.3.0

---

## ไฮไลต์

- **Governance ที่พิสูจน์ได้** — guarantee matrix ให้ทุกข้ออ้างเรื่องการกำกับมี id
  (`GM-01`…`GM-28`), ระดับ และ check ที่ใช้พิสูจน์; proof harness แสดงแถวที่บังคับใช้แบบครบวงจร
  และการรันจริงครั้งแรกผ่านครบ 14 จาก 14 scenario
- **Audit log ที่ตรวจจับการแก้ไขได้** — audit row ต่อกันเป็น hash chain, มี endpoint และ CLI สำหรับ
  verify, มี audit export แบบ signed ที่ verify แบบ offline ได้ และการ pause / resume / cancel run
  ถูก audit แล้ว
- **Gate approvers และ role `approver`** — human gate ระบุได้ว่าใครตัดสินได้ กัน requester ออกได้
  และให้ admin override ได้ก็ต่อเมื่อให้เหตุผล ทุกการตัดสินมีหลักฐาน (receipt) และ gate ที่ไม่มีใคร
  มีสิทธิ์ตัดสินจะส่งการแจ้งเตือน
- **Gate-required workers** — admin ทำเครื่องหมาย worker ได้ เพื่อให้ Atlas เข้าถึง worker นั้นได้
  เฉพาะหลัง human gate ที่เข้าเงื่อนไข ทางอื่นทั้งหมดถูกปฏิเสธและ audit และ visit ที่ dispatch ไปแล้ว
  จะไม่ถูกส่งซ้ำภายใต้ approval เดิม
- **การกู้คืนหลัง restart และ atomic checkpoint** — run ที่ถูก pause ระหว่างมีงานค้างต้องได้รับ
  อนุญาตกู้คืนอย่างชัดเจนหลัง restart ผลของ node ถูก commit ใน transaction เดียว และ completion
  webhook ที่หายไปจะถูกกู้คืน
- **GUI เดียว การเตือนที่ไปถึงคน และ demo** — flow-designer เป็น GUI ของผลิตภัณฑ์ (กล่อง approval
  ของผู้อนุมัติ การแก้ไข approvers และ gate-required) การเตือน approval ตาม SLA ไปถึงคนผ่าน
  sidecar `notify/` และ `scripts/demo_stack.py` เปิด Atlas ตัวจริงพร้อม run ที่จอดรออยู่ที่ gate

---

## หลักฐานการกำกับ (Governance proof)

- **Guarantee matrix (E1)** — `docs/specs/guarantee-matrix.md` ให้ทุกข้ออ้างเรื่องการกำกับมี id
  ระดับเดียว (`enforced-atlas`, `enforced-worker`, `declared`, `not-guaranteed`), กลไกที่ใช้, check
  แบบ hermetic ที่พิสูจน์ และข้อจำกัด `scripts/check_guarantees.py` ตรวจการอ้างอิง และรันตาราง
  สิทธิ์ role × route ที่เขียนด้วยมือ (รวมการตัดสิน approval ที่ `viewer` / `auditor` ต้องถูกปฏิเสธ)
  กับ server แบบ hermetic ตัวจริง
- **Audit log ที่ตรวจจับการแก้ไขได้ (G2)** — ทุก audit row ต่อกันเป็น hash chain (`prev_hash` /
  `row_hash`, SHA-256, ไม่ใช้ key) ภายใน transaction ของผู้เขียนเอง เพิ่ม `GET /api/audit/verify`
  (admin/auditor), `python3 -m atlas.admin audit-verify` และ audit export แบบ signed ที่ verify แบบ
  offline ได้ (`python3 -m atlas.usage audit-export` / `audit-verify`) ส่วน row จาก `GET /api/audit`
  ได้ `prev_hash` และ `row_hash` เพิ่ม
- **การควบคุม run ถูก audit** — pause, resume, cancel และ
  `POST /api/workflows/{id}/test-approval-webhook` เขียน audit row พร้อมตัวตนผู้กระทำ
  (`workflow_run.paused` / `.resumed` / `.cancelled`, `workflow.approval_webhook_tested`) การ cancel
  บันทึก approval ที่ถูกยกเลิกไปด้วย และ pause กับ resume เป็น transition แบบ check-and-set ที่ atomic
- **Gate approvers (G1, [ADR 0003](adr/0003-human-gate-approvers.md))** — `human_gate` มี
  `approvers` (`users`, `roles`, `exclude_requester`) ได้ Atlas เก็บรายชื่อบัญชีที่มีสิทธิ์ไว้กับแต่ละ
  approval ตอนที่ gate เปิด และมีเพียงบัญชีเหล่านั้นที่ยังมีสิทธิ์ตัดสินอยู่เท่านั้นที่ approve, reject
  หรือเลือก choice ได้ admin ที่อยู่นอกรายชื่อต้องส่ง `override: true` พร้อม `reason` ที่บังคับ ส่วน
  requester ที่ถูกกันออกและตัวตนที่ไม่มี ID อย่าง `local` / `legacy` ตัดสินไม่ได้ ทุกการปฏิเสธถูก
  audit ส่วน gate ที่ไม่มี `approvers` ทำงานเหมือนเดิม
- **role `approver` และ receipt** — role ใหม่ `approver` มีสิทธิ์อ่านและตัดสิน approval เท่านั้น
  ทุก Approval คืน `decided_by`, `decided_by_username` และ `decided_via` (`eligible` |
  `admin_override` | `legacy`) ส่วน trigger คืน `created_by` และ `created_by_username` และ run ใหม่
  ที่เริ่มจาก trigger คืน receipt `trigger` นอกจากนี้ `GET /api/approvals?eligible=me` แสดง approval
  ที่ผู้เรียกตัดสินได้
- **gate ที่ไม่มีผู้อนุมัติ และ validation แบบมีชนิด** — gate ที่เปิดโดยไม่มีใครมีสิทธิ์จะค้างเป็น
  pending และส่งการแจ้งเตือน `approval_unstaffed` แบบ signed หนึ่งครั้ง (contract v1) ซึ่ง `notify/`
  แปลงเป็นข้อความถึงคน ส่วนการ save, activate, validate, import pack และ AI draft/repair คืน
  `400 invalid_gate_approvers` แบบมีชนิด (`node_key`, `reason`)
- **Gate-required workers (G4, [ADR 0004](adr/0004-gate-required-workers.md))** — admin ทำเครื่องหมาย
  worker ด้วย `POST /api/workers/{worker_id}/gate-required` (มี audit) จากนั้น Atlas จะ push ไฟล์และ
  dispatch job ไปยัง worker นั้นเฉพาะ node ที่ node ก่อนหน้าโดยตรงเป็น human gate ที่มี `approvers`
  และ `exclude_requester: true` (หรือ join แบบ `all` หนึ่งตัวที่รับจาก gate แบบนั้นเท่านั้น) โดยตรวจ
  กับ snapshot ของ run ก่อน push ไฟล์ ตอน submit และก่อนส่ง request ออกไป job แบบ ad-hoc,
  route preview, handoff และ AI builder ได้ `403 worker_gate_required` ส่วน definition, pack และ
  AI draft ที่ pin worker นั้นไว้โดยไม่มี gate คุ้มได้ `400 workflow_worker_gate_required` visit ที่ไปถึง
  worker แล้วจะไม่ถูกส่งซ้ำภายใต้ approval เดิม (`worker_gate_required_recovery_replay`) ทุกการ
  ปฏิเสธถูก audit, ทุก response ของ Worker มี `gate_required` และ worker ที่ไม่ได้ทำเครื่องหมาย
  ทำงานเหมือนเดิม
- **การกู้คืนหลัง restart และ atomic checkpoint (B1)** — run ที่ถูก pause ขณะที่ worker หรือ manager
  node ยังทำงานอยู่ จะถูกย้ายเป็น `recovery_required` หลัง restart และการเรียก
  `POST /api/workflow-runs/{run_id}/resume` แบบธรรมดาจะคืน 400 เดิมที่ขอ `retry_interrupted` ส่วน
  run ที่ pause อย่างเรียบร้อยและ held run ยัง resume ได้เหมือนเดิม ผลลัพธ์สุดท้ายของ node, event
  และ edge รวมทั้ง queue และ counter ของ run ถูก commit ใน transaction เดียว completion webhook ที่
  หายไปตอน crash จะถูกสร้างใหม่ตอน start ครั้งถัดไป แม้ run นั้นจะมี delivery row อื่นอยู่แล้ว การ
  cancel run ที่อยู่ใน `recovery_required` จะยกเลิก job ที่ยังรันอยู่ของ node ที่ถูกขัดจังหวะด้วย และ
  การ shutdown จะรอให้การ reconcile outbound ตอน start ทำงานเสร็จ
- **Governance proof harness และหลักฐานจากการรันจริง (E2)** — `poc/governance_proof/` รันหนึ่ง
  scenario ต่อแถวใน matrix ที่แสดงแบบครบวงจรผ่าน Atlas API ได้ ตั้งแต่ gate ข้าม restart ไปจนถึง
  การปฏิเสธตาม G1/G4 และ tool allow-list ที่ worker บังคับ (GM-26) ส่วนแถวที่ต้องจำลองความผิดพลาด
  หรือตรวจในเครื่องถูกทำเครื่องหมาย `E2 hermetic-only:` `--mock` เป็น self-test ที่ติดป้าย MOCK
  ส่วน `--live` รันกับ Atlas ของ operator และ worker สองตัวที่สร้างด้วย agent-builder แล้วเขียน
  หลักฐานคู่หนึ่งที่ตัดข้อมูลอ่อนไหวออกแล้วไว้ใต้ `docs/evidence/` (มีเฉพาะ id, state, code, ชื่อ
  tool และ hash) โดย job แบบ read-only ใช้ model ที่ pin ไว้ใน `agentspec.json` ของ package
  หลักฐานจากการรันจริงครั้งแรก:
  [`docs/evidence/2026-12-02-atlas-2187a6b-thclaws-0.146.0.md`](evidence/2026-12-02-atlas-2187a6b-thclaws-0.146.0.md)
  (+ `.json`) ผ่าน 14/14 และมี check ใหม่ `scripts/check_governance_proof.py`

## GUI เดียว และ demo ในคำสั่งเดียว

- **Demo stack ในคำสั่งเดียว (U3)** — `python3 scripts/demo_stack.py` เปิด Atlas ตัวจริงบน database
  ชั่วคราวและ port แบบ loopback พร้อม mock worker ที่ตอบตามสคริปต์ จากนั้น import pack ที่มากับระบบ
  สร้างผู้ใช้ demo ให้ทุก role และทิ้ง run "Citizen complaint handling" หนึ่งตัวไว้ที่ human gate แล้ว
  พิมพ์ URL และรหัสผ่านที่สร้างขึ้น authentication ยังเปิดอยู่ ตัวแปร `ATLAS_*` และ `.env` ไม่มีผล
  และ Ctrl+C จะรอ request และงานที่ค้างอยู่ก่อนลบข้อมูลชั่วคราว gate ของ run ที่จอดรออยู่ได้ `approvers`
  `{"roles": ["approver"], "exclude_requester": true}` ในสำเนา workflow ของ stack เอง (pack ที่มากับระบบ
  ไม่ถูกแก้) `demo-operator` ซึ่งเป็นคนเริ่ม run จึงได้ `403 approval_not_eligible` และ `demo-approver`
  เป็นคนตัดสิน มี check ใหม่คือ `scripts/check_demo_stack.py` ซึ่งรันจาก export ด้วย `git archive` ได้ด้วย
  ส่วน runbook ของ flow-designer `docs/runbooks/demo-stack.md` บอกวิธี
  ชี้ GUI มาที่ stack นี้
- **กล่อง approval ของผู้อนุมัติ (U1, flow-designer)** — หน้า `/approvals` (`eligible=me`), receipt
  ของการตัดสินบนหน้ารายละเอียด run, ข้อความ "No eligible approver" สำหรับ gate ที่ไม่มีผู้อนุมัติ และ
  สำหรับ admin มีการ override ที่ต้องระบุเหตุผล ผู้อนุมัติจึงไม่ต้องตัดสินผ่าน API อย่างเดียวอีกต่อไป
- **G1 + G4 ใน flow-designer (U2)** — ตัวแก้ gate แก้ `approvers` ได้ หน้า Fleet แสดง `gate_required`
  และให้ admin ตั้งค่าได้ การปฏิเสธจาก gate-required มีข้อความของตัวเองที่ชี้ไปที่ node ใน editor
  แทนที่จะดูเหมือนปัญหาเรื่อง role หน้ารายละเอียด run อธิบายความล้มเหลวจาก gate-required และการ
  fire trigger แจ้งว่าผู้สั่ง fire จะเป็น requester
- **บันทึกการปลด atlas-control-web (U0)** — `docs/ATLAS_CONTROL_WEB_RETIREMENT.md` ใน flow-designer
  เทียบทุกความสามารถของ console ที่ปลดไปแล้วกับ flow-designer และบันทึกส่วนที่ขาดเป็นงานติดตามของ
  flow-designer

U0, U1 และ U2 อยู่ใน repository ของ flow-designer และไม่ได้แก้ code ของ Atlas

## การเตือน การแจ้งเตือน AI Draft และ ops console

- **การเตือน approval ตาม SLA** — approval ที่ค้างอยู่จะนับอายุใน scheduler tick และส่ง webhook
  `approval_overdue` แบบ signed หนึ่งครั้งต่อเกณฑ์ที่ตั้งไว้ (`policy.approval_webhook_url` /
  `policy.approval_overdue_hours`) ตำแหน่งในรายการชั่วโมงคือระดับการ escalate
- **ทดสอบ webhook** — `POST /api/workflows/{id}/test-approval-webhook` ส่งการเตือนจำลองหนึ่งครั้ง
  ไปยัง URL ที่การ sweep จะใช้จริง โดยไม่เขียน delivery row จึงรู้ได้ทันทีถ้าตั้งตัวรับ (receiver) ผิด
- **contract v1 ของ `approval_overdue`** — body ของ webhook เป็น contract ที่ประกาศไว้: field เพิ่มได้
  อย่างเดียว และการเปลี่ยนแบบ breaking จะออกเป็นชื่อ event ใหม่ (`approval_overdue.v2`) ประกาศไว้ใน
  API reference §14 (EN/TH), `input-adapter-contract.md` §7.1 และ `openapi.yaml` (`webhooks:` +
  `ApprovalOverdueEvent`, ขยับเป็น 1.4.0) และ `scripts/check_docs.py` จะ fail ถ้าคำประกาศหายไป
- **`notify/` — sidecar Atlas Notify** — ตัวรับ `approval_overdue` ที่ deploy ได้: verify HMAC บน
  raw byte, dedup แบบถาวรด้วย SQLite (restart กลางการ retry จะไม่แจ้งซ้ำ), ช่องทาง SMTP และ
  Telegram ที่ส่งแยกกันต่อเป้าหมาย และ routing จาก config แบบ JSON (`node_key` × `level`,
  walk-down + fallback) โดย secret อยู่ใน environment เท่านั้น และหัวเรื่องอีเมลมีการป้องกัน header
  injection ส่วน `notify/check_notify.py` เข้าร่วม gate
- **ตัวรับต้นแบบ** — `poc/approval_reminder_receiver.py` ตัวรับแบบ stdlib ที่รันได้ แสดงครึ่งที่ Atlas
  ไม่ได้สร้างให้ คือการแปลง delivery เป็นข้อความถึงคน
- **AI Draft** — context ของ builder ได้ contract ของ trigger แยกตามชนิด บล็อก `dsl_boundary` และ
  ค่าคงที่ของคำศัพท์ที่ล็อกให้ตรงกับ validator คำตอบของ model ที่ห่อด้วย Markdown fence จะถูก parse
  แทนที่จะเสียค่า retry และรายการใน `triggers` ที่ไม่ใช่ object จะถูกตัดทิ้งพร้อมคำเตือน แทนที่จะทำให้
  draft ทั้งชุดล้ม
- **Ops console** — จัดการ approval ใน console ได้, มีหน้าเอกสารที่ host เอง และมีหน้า Deliveries
  (admin/operator/auditor) แสดงการเตือน approval และ webhook เมื่อ run จบ พร้อม chip กรองสถานะ,
  badge บนเมนูที่นับ row `failed` และปุ่ม Retry ต่อ row สำหรับ operator และ admin นอกจากนี้ข้อความ,
  การใช้บนมือถือ, accessibility, สถานะ error, ขั้นตอนยืนยัน และความละเอียดของ audit ก็ดีขึ้นด้วย

## Workflow, ไฟล์ และ pack

- **Held run** — `POST /api/workflow-runs` รับ `"hold": true` เพื่อสร้าง run ที่เริ่มต้นในสถานะ pause
  จึงแนบไฟล์ input ได้โดยไม่มี race ก่อนสั่ง resume ให้เริ่มทำงาน
- **pack `document_brief`** — demo แบบไฟล์เข้า/ไฟล์ออกที่มากับระบบ (held run → upload handoff →
  analyst เขียน `executive_brief.md` → human review) และ check ของ pack ที่ validate และ import ทุก
  pack ที่มากับระบบบน database เปล่า
- **`collect_required`** — worker/manager node ที่ประกาศ `collect_files` ทำให้ node ล้มได้เมื่อการ
  collect ไม่ได้ artifact เลย ส่วน job เองยังสำเร็จ
- **array `warnings`** — response ของการ create, update, validate และอ่าน workflow รวมทั้งการ import
  pack รายงาน field ที่รับไว้แต่ไม่มีผล (ตอนนี้คือ `collect_files` บน node ที่ไม่ใช่ worker/manager)
  graph แบบนี้ยัง save ได้ และ ops console แสดงคำเตือนนี้บนหน้ารายละเอียด run
- **`GET /api/artifacts`** — รายการ artifact ทั้งระบบแบบแบ่งช่วง พร้อมยอดรวมที่ถูกต้อง และมุมมอง
  metadata อย่างเดียวที่ต้องเลือกเปิด พร้อม selector ที่เข้มงวด
- **`workflow.interface` v1** — contract input/output แบบ additive สำหรับ workflow definition,
  direct run, การ fire trigger, run snapshot และ solution pack มีเอกสารใน ADR 0002

## การเชื่อม thClaws

- **stream ของ worker ที่เงียบ** — stream ที่เงียบนานหนึ่ง `ATLAS_REQUEST_TIMEOUT` ตอนนี้ล้มด้วย
  error ที่ชัดเจน "worker stream idle for N s" แทน `OSError: cannot read from timed out object`
  และการอ่าน body แบบมีขอบเขตได้รับการแก้แบบเดียวกัน thClaws ส่ง keepalive ทุก 15 วินาที ค่า
  เริ่มต้น 30 วินาทีจึงไม่ได้รับผลกระทบ ควรตั้ง `ATLAS_REQUEST_TIMEOUT` ให้มากกว่า 15 วินาที

## การแก้บั๊ก

- **เวลาที่จอดรอที่ human gate ไม่นับรวมใน `policy.max_minutes` อีกต่อไป** — เดิม approval ที่ตอบ
  หลังเลย `max_minutes` จะถูกบันทึกเป็น `approved` แล้ว run ก็ล้มอยู่ดี
- **`SIGTERM` ทำ shutdown แบบเดียวกับ Ctrl+C** ทำให้ `systemctl stop` ปิด Atlas อย่างเรียบร้อย แทน
  การสั่งปิด process ทันที
- **job ของ node ถูกผูกกับ runtime node ก่อน dispatch** worker ที่ทำงานเร็วจึงไม่ทำให้ไฟล์ที่ collect
  ได้หลุดออกจาก run อีก
- **ผลการ collect ไฟล์ขึ้นบน timeline ของ run** เป็น `files.collected` หรือ
  `files.collection_failed` พร้อม node key และเฉพาะจำนวนเท่านั้น
- **intent ของ `push_files` ไม่หายบนเส้นทางการตัดสินของ human gate และหลัง restart** จึงวาง gate
  ไว้ระหว่าง node ที่ collect ไฟล์กับ worker ที่รับไฟล์ได้
- **ปิดช่องที่เรียก `run_workflow` โดยตรงแล้วข้าม validation ของ workflow interface** พร้อมขยาย
  coverage ของ edge case ส่วนการตรวจว่าตัวเลขเป็นค่าจำกัด (finite) เปลี่ยนมาใช้ `math.isfinite`

## เอกสาร

- **เอกสารสถานะและการวางตำแหน่ง (S1)** — `docs/status-en.md` / `docs/status-th.md`: Atlas คืออะไร
  (process control plane ที่ workflow เป็นหน่วยของการควบคุม), อะไร ship แล้ว โดยแต่ละความสามารถ
  อ้าง `GM-xx` ของตัวเอง, อะไรไม่รับประกัน, component และ repository (flow-designer เป็น GUI ของ
  ผลิตภัณฑ์, console ในตัวเป็น ops fallback แบบเรียบง่าย, atlas-control-web ปลดเมื่อ 2026-11-30) และ
  การเทียบ layer ที่ระบุวันที่ ส่วน `scripts/check_docs.py` บังคับให้ EN/TH ตรงกันและให้ทุกแถวใน
  matrix ถูกอ้างถึง
- **ADR 0003 ถึง 0005** — `docs/adr/0003-human-gate-approvers.md` และ
  `docs/adr/0004-gate-required-workers.md` (accepted 2026-12-01 และ implement เป็น G1 และ G4) และ
  `docs/adr/0005-sso-oidc.md` (`Proposed`; G3 พักไว้)
- **Threat model** — `docs/specs/threat-model.md` บันทึกข้อจำกัดของ audit chain (G2), การกู้คืนหลัง
  restart (B1) และความเสี่ยงที่ยอมรับของ gate-required ว่า approval ไม่ได้ตรึง input ของ run
- **แผนงาน** — `docs/plans/governance-proof-plan.md` แผนที่ release นี้ทำตาม และ
  `docs/plans/atlas-notify-plan.md` พร้อมรายการที่ตั้งใจเลื่อนไว้ (LINE, ปฏิทิน, UI สำหรับ routing)

---

## สิ่งที่ไม่อยู่ใน release นี้ / ข้อจำกัดที่ทราบ

- **SSO/OIDC (G3) พักไว้** — ยังใช้ผู้ใช้, session และ API token ของ Atlas เอง และ ADR 0005 ยังเป็น
  `Proposed`
- **ไม่มี test job แบบ ad-hoc ใน GUI** — ขั้น U5 ถูกเจ้าของระบบตัดออกเมื่อ 2026-12-02 การประกอบ job
  แบบ ad-hoc ยังอยู่นอกขอบเขตของ flow-designer
- **gate ไม่หมดอายุเอง (GM-19)** — gate รอไปเรื่อย ๆ ระดับ escalate ส่งได้แค่การเตือน ไม่ได้ทำให้
  gate หมดอายุ และไม่ approve, reject หรือโอน gate ให้คนอื่น
- **การยึด audit head ไว้นอกเครื่องจะตามมาภายหลัง** — ตอนนี้ Atlas มี head และ export แบบ signed
  การเขียนทับทั้ง chain อย่างสอดคล้องกัน หรือเขียนทับส่วนท้ายที่ยังไม่มี head ที่บันทึกไว้ครอบคลุม จะ
  ตรวจพบได้ก็ต่อเมื่อเทียบกับ head ที่บันทึกไว้ก่อนหน้านอก database เท่านั้น
- **approval ไม่ได้ตรึง input ของ run** — artifact และไฟล์ยังเปลี่ยนได้หลัง gate ปล่อยงานแล้ว
  (ความเสี่ยงที่ยอมรับ, ADR 0004 decision 13)
- **gate แบบจำกัดผู้อนุมัติเป็นการรับประกันสำหรับ production** — เมื่อเปิด `ATLAS_LOOPBACK_NO_AUTH`
  admin `local` ที่ไม่ส่ง header สามารถสร้างบัญชีแล้วใช้บัญชีนั้น override gate แบบจำกัดได้ (มี audit)
- **ขอบเขตของหลักฐานจากการรันจริง** — การรันจริงครั้งแรกทำบนเครื่องเดียวผ่าน loopback ไม่ใช่ host
  production (ไม่มี TLS, firewall หรือเครือข่ายข้ามเครื่อง) และใน GM-26 model ไม่ได้เรียก tool เลย
  จึงแสดงได้ว่าไม่มีการใช้ shell แต่ไม่ได้แสดงการปฏิเสธ shell
- **สิ่งที่ไม่รับประกัน** — การอนุมัติทีละ tool call ภายใน job (GM-16), การทำงานต่อเมื่อ host ล่ม
  (GM-20), SSO ขององค์กร (GM-21) และข้ออ้างแบบไม่มีเงื่อนไขเรื่อง signing, model key และรายการ tool
  (GM-09, GM-14, GM-15; มีแถวที่แคบกว่าซึ่งบังคับใช้แล้ว) ดู [guarantee matrix](specs/guarantee-matrix.md)
- **ยกมาจากรุ่นก่อน** — CDR schema, provisioning target, endpoint save-key ของ BYOK และ HA ยังรอการ
  ยืนยันจากภายนอก

## การตรวจสอบ (Verification)

gate ของ release คือ `./scripts/gate.sh` (hermetic, offline) คู่กับ `./scripts/lint.sh` (ruff, bandit
และ mypy ที่ pin เวอร์ชันไว้) ทั้งสองผ่านสีเขียวจาก tree ที่สะอาดตอนปิดงาน (wrap) เมื่อ 2026-12-03
และอีกครั้งที่ commit ของ release เมื่อ 2026-12-04
hermetic check ใหม่ใน release นี้: `check_guarantees.py`, `check_audit_chain.py`,
`check_gate_approvers.py`, `check_gate_required.py`, `check_governance_proof.py` และ
`check_demo_stack.py` ซึ่งผ่าน mutation test ทุกตัว รวมทั้ง `check_workflow_status.py` และ
`notify/check_notify.py`
