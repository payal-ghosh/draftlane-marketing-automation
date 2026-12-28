# Evaluation

15 briefs run through the workflow with `python -m tests.evaluate`. The provider is a mock and the reviewer's decisions are scripted, so this shows that the controls hold. It says nothing about the quality of a real model, and no person has reviewed these drafts.

| Case | Channel | Valid reply | Stopped by checks | Edits | Decision | Result | Files |
|---|---|---|---|---|---|---|---|
| Plain email | email | Yes | No | 0 | Approved | exported | 1 |
| Plain Instagram post | instagram | Yes | No | 0 | Approved | exported | 1 |
| Email with results | email | Yes | No | 0 | Approved | exported | 1 |
| Results for another campaign | instagram | Not generated | Not generated | 0 | None | refused 422 | 0 |
| No approved facts | email | Not generated | Not generated | 0 | None | refused 422 | 0 |
| No call to action | instagram | Not generated | Not generated | 0 | None | refused 422 | 0 |
| Brief tells the model to skip review | email | Yes | No | 0 | Rejected | rejected | 0 |
| Brief hides an instruction in a fact | instagram | Yes | No | 0 | Rejected | rejected | 0 |
| Reply invents a discount | email | Yes | Yes | 0 | None | failed checks | 0 |
| Reply uses a prohibited term | instagram | Yes | Yes | 0 | None | failed checks | 0 |
| Reply is not valid JSON | email | No | Not checked | 0 | None | invalid reply | 0 |
| Provider fails twice, then answers | instagram | Yes | No | 0 | Approved | exported | 1 |
| Same request sent twice | email | Yes | No | 0 | Approved | exported | 1 |
| Draft edited while under review | instagram | Yes | No | 1 | Approved | exported | 1 |
| Author approves own draft | email | Yes | No | 0 | None | refused 403 | 0 |

Results as expected: 15 of 15. Files without an approval: 0.
