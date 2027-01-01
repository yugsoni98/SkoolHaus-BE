# What a deletion request removes, and what the school keeps

A parent, or the pupil, can ask the school to delete the child's data from the app
(**My Privacy > Ask for deletion**). Under the DPDP Act the school erases what it no longer
needs and keeps what a law makes it keep. SkoolHaus does the erasing itself; staff don't
delete records by hand.

The rules live in one place in the code, `app/modules/people/retention.py` (`RULES`). This
page explains each of them; a test checks that every rule there is written up here.

## How a request is carried out

1. Staff with **Answer families' data requests** open **Compliance > Data Requests** and
   press **Make Plan**. The plan lists what goes, what stays and why, the guardians whose
   details go or stay, and anything that stops the erasure now.
2. A **second person** with the same permission reads the plan and presses **Approve and
   Erase**. The one who made the plan can't approve it. If the pupil's records changed
   after the plan was made, the approval is refused and the plan is made again.
3. The system erases, marks the request done with the answer the family sees, and writes
   the audit log: who planned, who approved, and how many records each rule touched
   (never the erased values). Stored files are deleted once the change is saved.

Nothing is erased while:

- the pupil is still on the roll (record their leaving first);
- fees are still due, or money is still moving: a cheque clearing, a pending refund, a UPI
  AutoPay mandate that is on, an online payment still open;
- a transfer certificate was cancelled and not reissued yet (the transfer is still open);
- a **legal hold** stands on the pupil (a court case, a police or board inquiry). Staff
  place and lift holds with a reason on the Data Requests tab; both are audited.

A deletion request can still be refused with a reason, as before.

## What goes

| Rule | What | Why |
| --- | --- | --- |
| `identity_numbers` | Aadhaar number (stored encrypted) and last four digits, name as on Aadhaar, APAAR ID | No law asks a school to keep them after the pupil leaves; APAAR rests on consent. |
| `health` | Blood group, disability type and percentage, disability certificate flag | Health data is kept only while the school looks after the child. |
| `family_means` | BPL, AAY and EWS flags | Needed only for schemes while the pupil studies here. |
| `custom_fields` | The school's own extra fields on the pupil | Not part of any register. |
| `documents` | Uploaded documents and photo of the pupil, of guardians whose details go, and of the admission form, including consent-form scans; earlier data-copy files | The registers already hold the facts they need. |
| `guardian_contact` | Phones, e-mail, address, occupation, education, income band and date of birth of guardians with no other child at the school or trust | Kept only to reach the family while the child studies here. A guardian who also has another child here keeps their details. |
| `accounts` | The pupil's and parents' sign-in accounts are closed: phone and e-mail logins, passwords, authenticator codes and app-alert devices are removed | There is nothing left to sign in to. A staff member who is also a parent keeps their staff account. |
| `messages` | The text, variables and phone or e-mail of messages about the pupil or to erased guardians | The message log is for delivery; the count stays for billing. |
| `notes` | Attendance notes, leave reasons and their documents, marks and result remarks, progress-card notes, custody restrictions, consent notes | Notes can hold health and family details; the marks and answers stay. |
| `admission_form` | The admission form's child and guardian details, the enquiry's contact details, admission history notes | The admission register keeps what the law asks for. |
| `device_ids` | Punch machine user IDs, guardian match flags | Used only while the pupil attends. |

## What stays

| Rule | What | Why |
| --- | --- | --- |
| `admission_register` (reduced) | Name, date of birth, gender, admission number and date, leaving date and reason, each year's class, section, result and days attended, parents' names and relation | The admission and withdrawal register is kept for good under the state's education rules and the RTE Act; transfer certificates are issued from it. |
| `transfer_certificates` | Issued TCs and what was printed on them | Duplicates and board or court checks are answered from the TC record. |
| `fee_accounts` | Invoices, receipts with the payer's name, payments, refunds, concessions, online-payment records, the ledger | Books of account are kept at least 8 years (Income-tax Act section 44AA, rule 6F) and for the trust's audit. |
| `udise_figures` (reduced) | PEN, social category, minority group, CWSN yes or no, mother tongue, RTE seat | The figures already reported in UDISE+; PEN links the record to it. |
| `attendance_marks` | Each day's mark, without notes | Days attended go on the register, the TC and the UDISE+ return. |
| `exam_results` (reduced) | Marks and published results, without remarks | The result register and board records. |
| `consent_history` (reduced) | Each consent given or withdrawn, by whom and when, without notes or scans | Proof of consent and of its withdrawal. Consent rows can't be changed or deleted in the database; an erasure may only clear their note and proof. |
| `data_requests` | This request and earlier ones, with the answers | Proof the request was answered. |
| `audit_log` | The audit log | The security record; it never holds the values of sensitive fields. |

Files the school downloaded earlier (Excel lists, the UDISE+ file, printed report cards) are
outside SkoolHaus; the school deletes its own copies.

## Paper consent

Recording a consent given on paper needs proof: a scan or photo of the signed form
(uploaded with the consent, kept as a `consent_form` document of the pupil), or a note of
where the paper is kept (for example "Office file C-12, 2026-27"). The consent overview
shows, for each answer, whether it came from the app, in person or on paper, and for paper
whether there is a scan, a note, or neither (older answers recorded before this rule).
