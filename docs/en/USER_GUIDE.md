[Русский](../USER_GUIDE.md) | **English**

# ASTRA — user guide

For farm staff: how to sign in, what each role can do and how to carry out
day-to-day tasks. Installing and maintaining the server is covered in the
[README](../../README.en.md#quick-start), [DEPLOYMENT](DEPLOYMENT.md) and [RUNBOOK](RUNBOOK.md).

## 1. Sign-in and language

- The administrator gives you the address (for example, `https://astra.local`).
  Sign in with your email and password; if you have no account, click
  "No account? Request access": the farm administrator approves the request
  and assigns a role.
- After a series of failed attempts (10 by default), sign-in for that email
  from that address is locked for 15 minutes.
- The interface language is switched with **RU / EN** at the bottom of the
  side menu (in the header on a phone, under the form on the sign-in page).
  The choice is remembered for a year. Species and breeds are shown in the
  selected language (a breed's English name is set in the breed directory);
  animal names, groups and feeds are shown as they were entered. Emails are
  sent in the language you selected last.
- On a phone, open the menu with the ☰ button. The tag scanner is the
  "Scanner (PWA)" item; the page can be added to the home screen.

## 2. Roles

| Role | Main work | Can change |
|---|---|---|
| Administrator | Farm settings, users, cameras, VetIS | Everything |
| Owner | The whole farm, finance, CV Lab | Everything except server monitoring and the VetIS queue |
| Veterinarian | Treatments, drugs, plan, herd health | Veterinary records; the herd is read-only |
| Livestock specialist | Herd, groups, weighings, transfers, feed, counting | Herd records, feed, rations |
| Accountant | Costs, revenue, production cost, government exports | Finance, feed, government reporting |
| Viewer | Viewing and exports | Nothing |

Menu items a role cannot use are hidden. If a link leads to an object of
another farm, you will see "Not found" — this is expected.

## 3. Herd

**Add an animal:** "Animals" → "Add animal". The inventory number, species
and sex are required; group, breed, parents and date of birth are filled in
when known. On the animal card:

- **Identifiers** — ear tag, RFID, UNSM; one is marked as primary. A removed
  identifier is not deleted but deactivated with a date.
- **Files** — photos and documents (up to 25 MB each).
- **History** — all events of the animal with their correction chains.
- **PDF** — a printable animal card.

**Search:** the search box in the list finds animals by number, name or
identifier; filters by species, group and status. On a phone use
"Scanner (PWA)": point the camera at the tag.

## 4. Records: weighing, transfer, treatment

1. "Weighings" (or "Transfers", "Vet actions") → "New …".
2. Choose the animal and the date, fill in the fields and save.

Records **cannot be edited or deleted** — VetIS reporting requires this. A
mistake is fixed with a **correction** (a new record with a reason; the old one
stays in the history) or a **cancellation**. Reports and charts use only the
current record of each chain.

## 5. Veterinary care

- "Drugs" — a directory with **withdrawal periods** for meat and milk; the
  withdrawal period after a specific treatment is shown on the veterinary
  action card.
- "Vet plan" — planned treatments; overdue ones appear in "Notifications"
  and on the herd health dashboard ("Analytics" → "Herd health").

## 6. Feed and rations

- "Feed warehouse" → "Record a receipt": a batch with its supplier, warehouse
  and expiry date.
- "Feed issue" — consumption by a group; the stock and the "feeding horizon"
  (how many days the stock will last) are recalculated at once. Feed running
  low is shown in a dashboard widget.
- "Rations" — ration composition and assignment to groups; "Feeding report" —
  planned versus actual consumption for a period.

## 7. Finance

- "Costs" and "Revenue" — entries by cost centre and cost category.
- "Production batches" and "Overview" → "Calculator" — production cost with
  allocation of overhead costs.
- Lists can be exported to CSV for accounting software.

## 8. Cameras and head counting

- "Cameras" → "Add camera": a USB camera, an IP camera (RTSP), a depth camera
  (RealSense, ZED 2i) or a video file. The "Test connection" button in the
  camera list shows whether the camera responds.
- "Head counting" → "New session": draw the passage line on the frame, choose
  the direction and, to check the result against the register, a target
  group. Choose the count purpose: "Full group recount" (the whole group
  crosses the line, and the result is reconciled with the headcount) or
  "Moving part of the group" (the headcount is not reconciled; you may enter
  how many animals you expect and see the difference after review). Record
  the passage and click "Run the counting".
- The camera result is **preliminary**: the session gets the status "Awaiting
  review". Its page shows the counted values, the counting parameters and
  three actions: "Confirm unchanged", "Correct" (final numbers and a reason)
  and "Reject" (unusable recording, with an explanation). Only after a
  decision does the result become the record; every decision is kept in the
  review journal. If the farm setting "Camera counts are reviewed by another
  employee" is on, you cannot review a session you ran yourself.
- Every counted crossing shows its frame and its time in the video; the time
  is a link that opens the video at that moment, so you can look at each
  crossing before deciding.
- The "Possible undercount" warning means that the model found many animals
  with low confidence and did not count them. Review the video especially
  carefully and correct the result if needed.
- The "The model found no animals" warning means that there are no boxes at
  all, not even weak ones. This happens on an empty passage and also when the
  viewing angle or altitude does not suit the model, so check the zero result
  against the video.
- "Headcount reconciliations": a confirmed full group recount is compared
  with the group's headcount in the register at the recording time. Enter the
  recording time when you upload a video that was not recorded just now;
  otherwise the upload time is used. A discrepancy sends a
  notification; the register is not changed automatically — record a
  transfer or culling and close the reconciliation with a link to those
  events (or mark it "counting error" / "accepted").
- "Review quality" — the share of counts confirmed unchanged, corrected and
  rejected, the time counts wait for review, correction reasons; CSV export.
- "Video processing" — upload a clip (mp4, avi, mov, mkv, webm, m4v); the live
  frame with bounding boxes is shown during processing. Difficult frames (low
  model confidence) can be moved to a lab dataset for fine-tuning.
- "Condition by camera" — a body condition score from 1 to 5; a veterinarian
  can correct the score.

Without a model trained on the farm's own data, counting and scoring run on a
demonstration algorithm — production accuracy requires the lab (section 9).
A result of the demonstration algorithm cannot be confirmed unchanged: count
the animals in the video and enter the number with "Correct", or reject the
result.

## 9. CV Lab (administrator, owner)

1. "CV Lab" → "New lab session" → "New dataset".
2. Fill the dataset: import annotations (YOLO, COCO, Pascal VOC), extract
   frames from an uploaded video or move difficult frames. Annotate in the
   built-in editor (draw boxes with the mouse, choose the class with keys 1–9,
   delete a box with Delete).
3. A model "Run" on the dataset gives mAP, precision, recall, per-image
   counting (MAE, MAPE, bias, by image tag), speed and a PDF report. For
   off-the-shelf COCO models set "Model classes" to 18 and "Class mapping" to
   18:0. Select several runs → "Compare selected": a paired per-image
   comparison and a ZIP with the materials (manifest, metrics, per-image
   counts).
4. "Fine-tuning" → "New fine-tuning job": base model, dataset, number of
   epochs. Loss and mAP charts update every epoch; the result is a new model
   version with the "Draft" status. After checking it with a run, mark it as
   "Validated" or "In production".
5. "Live" — test a model on a live camera stream; the "Stop" button ends the
   session immediately.

Training needs the separate `celery-trainer` service (the server
administrator enables it).

## 10. IoT sensors

"IoT sensors" — the list of devices with their latest readings and data
freshness. Refresh the page to update it. Devices and their accounts are
created by the administrator ([mosquitto/README.en.md](../../mosquitto/README.en.md)).

## 11. Import, export, government reporting

- "Excel import" — animals from Excel (`.xlsx`; the columns are listed on the
  page) or from SELEKS (CSV); the result and errors are shown row by row.
- "Export" — Excel and the SELEKS format (CSV, Windows-1251).
- "Government system exports" → "Prepare file" (the animal registry or
  veterinary events for the selected country) → "Download" → after submitting
  the file, mark it as "Submitted".
- VetIS (Russia) works automatically: records go to the "VetIS exchange"
  queue; failed ones can be retried with "Retry", discrepancies are listed in
  "Data conflicts".

## 12. Notifications and PDF

- "Notifications" (the bell) — overdue treatments, feed running low, VetIS
  exchange and server failures (for the administrator).
- PDF reports (animal card, herd report, lab report) are prepared in the
  background: after clicking, wait for the "Download PDF" link.

## 13. Farm administration

- "Requests" — approve registrations with a role, or reject them.
- "Users" — create users, change roles, deactivate accounts (you cannot
  deactivate yourself).
- "Settings" — the farm name, species modules (small ruminants, dairy and
  beef cattle, horses) and maintenance mode: while it is on, data cannot be
  changed but can be viewed.

## 14. Troubleshooting

| What you see | What to do |
|---|---|
| "Access denied" / a menu item is missing | Your role does not allow it — contact the administrator |
| "The system is under maintenance" | Maintenance is in progress; changes are temporarily unavailable |
| A PDF takes a long time | Refresh the page after a minute; if that does not help, tell the administrator (background tasks are not running) |
| A camera is "Disconnected" | Check the camera's power and network, then use "Test connection" in the camera list |
| The scanner cannot open the phone camera | HTTPS and browser permission to use the camera are required |

Server administrators: see "Troubleshooting" in
[DEPLOYMENT](DEPLOYMENT.md#troubleshooting) and the [RUNBOOK](RUNBOOK.md).
