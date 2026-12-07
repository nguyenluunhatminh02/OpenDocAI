# Manual E2E Checklist: Upload → Run → Detail UI

This checklist covers the core user journey through the OpenDocAI web interface.
Use this for manual testing or as a reference for future automated E2E tests.

## Prerequisites

- [ ] Next.js dev server running (`npm run dev` in `apps/web/`)
- [ ] FastAPI backend running (`uvicorn opendoc_ai.api.app:app --reload`)
- [ ] Test user account or API key configured
- [ ] Test documents available (PDF, images, DOCX)

---

## 1. Upload Flow

### 1.1 Authentication
- [ ] Navigate to `http://localhost:3000`
- [ ] If auth enabled: log in with valid credentials
- [ ] Verify workspace selector appears (if multi-workspace)
- [ ] Verify unauthorized access redirects to login

### 1.2 Document Upload
- [ ] Click "Upload" or drag-and-drop area
- [ ] Select a test PDF file
- [ ] Verify file name appears in upload queue
- [ ] Verify upload progress bar shows
- [ ] Verify upload completes without errors
- [ ] Verify document appears in document list
- [ ] Repeat with different file types (DOCX, PNG, JPG)

### 1.3 Upload Validation
- [ ] Try uploading file > 50MB (should fail with clear error)
- [ ] Try uploading unsupported file type (should fail)
- [ ] Try uploading duplicate file (should handle gracefully)
- [ ] Verify error messages are user-friendly

---

## 2. Processing Run Flow

### 2.1 Start Processing
- [ ] Select uploaded document from list
- [ ] Click "Process" or "Run Extraction"
- [ ] Verify processing options dialog appears (if applicable)
- [ ] Select extraction depth (basic/advanced) if prompted
- [ ] Click "Start"
- [ ] Verify run status shows "Processing" or "In Progress"

### 2.2 Monitor Progress
- [ ] Verify progress indicator updates (spinner, progress bar, or status text)
- [ ] Verify real-time updates (if SSE/WebSocket enabled)
- [ ] Verify can navigate away and return to check status
- [ ] Verify can cancel run (if feature exists)

### 2.3 Completion
- [ ] Verify run status changes to "Completed" or "Success"
- [ ] Verify completion timestamp appears
- [ ] Verify processing duration displayed
- [ ] Verify no errors in console/network tab

---

## 3. Detail View Flow

### 3.1 Results Overview
- [ ] Navigate to document detail page
- [ ] Verify extracted text/content visible
- [ ] Verify metadata displayed (author, date, page count, etc.)
- [ ] Verify classification labels shown (if applicable)
- [ ] Verify confidence scores displayed

### 3.2 Field Extraction Results
- [ ] Verify extracted fields listed (name, date, amount, etc.)
- [ ] Verify field values displayed
- [ ] Verify field confidence scores shown
- [ ] Click on field to see source location/highlight
- [ ] Verify groundedness indicators (source citations)

### 3.3 Artifacts & Exports
- [ ] Verify "Export" or "Download" button present
- [ ] Click export → verify JSON download works
- [ ] Click export → verify CSV download works (if available)
- [ ] Verify artifacts list (OCR images, intermediate files)
- [ ] Click artifact → verify preview/download works

### 3.4 Review & Feedback
- [ ] Verify "Review" or "Edit" button present (if applicable)
- [ ] Edit a field value → verify save works
- [ ] Submit feedback on extraction quality (if feature exists)
- [ ] Verify feedback stored and visible in admin view

---

## 4. Error Handling

### 4.1 Network Errors
- [ ] Stop backend server
- [ ] Try to upload document → verify clear error message
- [ ] Try to view results → verify graceful degradation
- [ ] Restart backend → verify UI recovers

### 4.2 Processing Errors
- [ ] Upload corrupted/invalid file
- [ ] Start processing → verify error shown
- [ ] Verify error message is actionable
- [ ] Verify can retry or delete failed run

### 4.3 Authentication Errors
- [ ] Clear session/cookies
- [ ] Try to access protected page → verify redirect to login
- [ ] Try expired API key → verify clear error

---

## 5. Performance & UX

### 5.1 Responsiveness
- [ ] Test on mobile viewport (375px width)
- [ ] Verify upload area usable on touch devices
- [ ] Verify tables/forms readable on small screens
- [ ] Verify no horizontal scroll on main content

### 5.2 Loading States
- [ ] Verify skeleton loaders or spinners during data fetch
- [ ] Verify "Loading..." text for long operations
- [ ] Verify buttons disabled during submission

### 5.3 Accessibility
- [ ] Navigate entire flow with keyboard (Tab, Enter, Esc)
- [ ] Verify focus indicators visible
- [ ] Verify ARIA labels on interactive elements
- [ ] Verify color contrast meets WCAG 2.1 AA
- [ ] Test with screen reader (VoiceOver/NVDA)

---

## 6. Edge Cases

- [ ] Upload 10+ documents in rapid succession
- [ ] Start multiple processing runs simultaneously
- [ ] Navigate away during upload → verify upload continues
- [ ] Refresh page during processing → verify state preserved
- [ ] Open multiple tabs → verify no conflicts
- [ ] Use browser back/forward buttons → verify no broken state

---

## 7. Integration Points

- [ ] Verify RAG search works (if enabled)
- [ ] Verify Q&A feature works (if enabled)
- [ ] Verify feedback API stores data correctly
- [ ] Verify audit log captures all actions
- [ ] Verify rate limiting works (if configured)

---

## Notes

- Record any bugs or UX issues in project issue tracker
- Take screenshots of key states for documentation
- Test with different browsers (Chrome, Firefox, Safari)
- Document any environment-specific issues

**Last updated:** 2026-12-06
