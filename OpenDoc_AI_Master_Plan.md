# OpenDoc AI — Master Blueprint & Learning Roadmap

> **OpenDoc AI** là dự án mã nguồn mở xây dựng một **Document Intelligence Engine** có khả năng tiếp nhận tài liệu, nhận diện nội dung và bố cục, trích xuất dữ liệu có cấu trúc, kiểm tra chất lượng và xuất kết quả để các ứng dụng khác sử dụng.
>
> **Định vị:** self-hosted, API-first, modular, measurable, Vietnamese-friendly.
>
> **Phiên bản tài liệu:** 1.0  
> **Ngày lập:** 03-12-2026  
> **Trạng thái:** Blueprint — chưa phải cam kết rằng mọi tính năng đã được triển khai.

---

## Mục lục

1. [Executive summary](#1-executive-summary)
2. [Product vision và positioning](#2-product-vision-và-positioning)
3. [Người dùng, use cases và phạm vi](#3-người-dùng-use-cases-và-phạm-vi)
4. [Functional requirements](#4-functional-requirements)
5. [Non-functional requirements](#5-non-functional-requirements)
6. [Kiến thức nền cần học](#6-kiến-thức-nền-cần-học)
7. [Document AI — kiến thức chuyên môn](#7-document-ai--kiến-thức-chuyên-môn)
8. [Lựa chọn công nghệ và thư viện](#8-lựa-chọn-công-nghệ-và-thư-viện)
9. [System architecture](#9-system-architecture)
10. [Document processing pipeline](#10-document-processing-pipeline)
11. [Canonical document schema](#11-canonical-document-schema)
12. [Database và data model](#12-database-và-data-model)
13. [API design](#13-api-design)
14. [AI/ML strategy và model management](#14-aiml-strategy-và-model-management)
15. [Evaluation, benchmark và chất lượng](#15-evaluation-benchmark-và-chất-lượng)
16. [Dataset và data annotation](#16-dataset-và-data-annotation)
17. [Security, privacy và trust](#17-security-privacy-và-trust)
18. [Testing strategy](#18-testing-strategy)
19. [Observability và vận hành](#19-observability-và-vận-hành)
20. [Deployment và performance](#20-deployment-và-performance)
21. [Repository structure](#21-repository-structure)
22. [Roadmap triển khai](#22-roadmap-triển-khai)
23. [Learning roadmap theo dependency](#23-learning-roadmap-theo-dependency)
24. [Definition of Done và acceptance criteria](#24-definition-of-done-và-acceptance-criteria)
25. [GitHub Open Source strategy](#25-github-open-source-strategy)
26. [Risks, trade-offs và quyết định kiến trúc](#26-risks-trade-offs-và-quyết-định-kiến-trúc)
27. [Việc cần làm đầu tiên](#27-việc-cần-làm-đầu-tiên)
28. [Glossary](#28-glossary)
29. [Tài liệu tham khảo](#29-tài-liệu-tham-khảo)

---

# 1. Executive summary

## 1.1 OpenDoc AI giải quyết vấn đề gì?

Tài liệu thực tế không chỉ là text. Một PDF có thể chứa:

- Text có thể select/copy (born-digital PDF).
- Ảnh scan cần OCR.
- Tiêu đề, heading, paragraph và danh sách.
- Bảng có nhiều hàng/cột, ô gộp và header nhiều tầng.
- Hình ảnh, biểu đồ, caption và chú thích.
- Công thức toán học.
- Form và cặp key-value.
- Header/footer, số trang, watermark, con dấu.
- Nhiều cột và reading order phức tạp.
- Tiếng Việt, tiếng Anh hoặc nội dung trộn ngôn ngữ.

Các pipeline đơn giản thường trích text tuyến tính, làm mất quan hệ giữa các thành phần. Hậu quả là dữ liệu sai, bảng bị vỡ, thứ tự đọc sai, citation không chính xác và downstream RAG trả lời kém.

OpenDoc AI xử lý bài toán từ **file gốc → nội dung có cấu trúc + provenance + quality signals**. Chatbot/RAG là ứng dụng downstream, không phải lõi duy nhất của sản phẩm.

## 1.2 Sản phẩm đầu ra

Mỗi tài liệu sau khi xử lý nên có:

1. **Original file** bất biến để có thể xử lý lại.
2. **Document metadata**: loại file, số trang, kích thước, checksum, ngôn ngữ dự đoán.
3. **Structured document**: pages, elements, reading order, bounding boxes.
4. **Extracted assets**: hình ảnh, bảng, biểu đồ hoặc crop liên quan.
5. **Exports**: JSON, Markdown, text; HTML là lựa chọn bổ sung.
6. **Quality report**: cảnh báo OCR, trang lỗi, vùng không nhận diện, confidence nếu engine hỗ trợ.
7. **Processing provenance**: engine/model/version/config dùng để tạo kết quả.

## 1.3 Nguyên tắc thiết kế

- **Parse first, generate later:** ưu tiên trích xuất xác định được bằng parser/OCR; chỉ dùng LLM/VLM ở nơi cần suy luận.
- **Preserve structure:** không flatten toàn bộ tài liệu thành một chuỗi text.
- **Evidence-first:** mỗi element phải có nguồn gốc trang/vị trí khi khả thi.
- **Adapter-based:** có thể thay OCR/parser/model mà không viết lại toàn hệ thống.
- **Human-reviewable:** người dùng có thể xem trang gốc song song với kết quả.
- **Measurable:** phải có bộ dữ liệu chuẩn và metrics, không đánh giá bằng cảm giác.
- **Local-first:** chạy self-host được; external AI provider là opt-in.
- **No premature model training:** giai đoạn đầu tích hợp pretrained models, chỉ fine-tune khi benchmark chỉ ra nhu cầu rõ ràng.

## 1.4 Một câu mô tả sản phẩm

> OpenDoc AI turns PDFs and images into structured, traceable, machine-readable documents — with configurable OCR, layout analysis, table extraction, and Vietnamese-first evaluation.

---

# 2. Product vision và positioning

## 2.1 Tầm nhìn

Xây dựng một lớp hạ tầng mã nguồn mở giúp developer đưa tài liệu không cấu trúc vào ứng dụng phần mềm dưới dạng dữ liệu có cấu trúc, có thể kiểm chứng và dễ tích hợp.

OpenDoc AI nên phát triển theo ba lớp:

| Layer | Trách nhiệm | Ví dụ |
|---|---|---|
| Document Intelligence Core | Parse, OCR, layout, table, extraction | PDF → document JSON |
| Platform/API | Upload, jobs, versions, auth, storage, API | REST API, Web UI |
| Applications/Integrations | Search, RAG, workflow, connectors | Knowledge assistant, invoice workflow |

## 2.2 Sản phẩm không nên là gì?

Ở MVP, không cố gắng trở thành:

- Một hệ thống thay thế mọi PDF editor.
- Một foundation model tự huấn luyện từ đầu.
- Một chatbot tổng quát.
- Một hệ thống tự động quyết định pháp lý/tài chính/y tế.
- Một nền tảng multi-tenant SaaS phức tạp trước khi có người dùng.
- Một bản sao hoàn chỉnh của Docling, PaddleOCR, MinerU hoặc Unstructured.

## 2.3 Khác biệt cần tạo ra

Các thư viện parsing mạnh đã tồn tại. Không nên cạnh tranh bằng tuyên bố “parse tất cả tốt hơn” khi chưa có số liệu. Khác biệt nên đến từ:

1. **Vietnamese-first evaluation:** bộ benchmark thực tế có tiếng Việt, dấu, bảng biểu, biểu mẫu và scan chất lượng không đồng đều.
2. **Evidence & review:** trang gốc, crop, element và vị trí hiển thị đồng bộ; người dùng sửa kết quả và lưu review.
3. **Engine comparison:** cùng một tài liệu chạy qua nhiều engine, so sánh kết quả, tốc độ và lỗi.
4. **Structured output contract:** schema ổn định, phiên bản hóa và dễ tích hợp.
5. **Self-hosted developer experience:** Docker Compose, REST API, SDK/CLI, logs dễ hiểu.
6. **Quality gates:** hệ thống có thể từ chối hoặc yêu cầu review nếu kết quả không đủ tin cậy.

## 2.4 Product principles

- Không ghi đè file gốc.
- Không âm thầm bỏ trang hoặc element.
- Không biến model confidence thành “độ chính xác” nếu chưa calibration.
- Không để LLM tự bịa dữ liệu khi thiếu bằng chứng.
- Không gửi tài liệu ra ngoài nếu người quản trị chưa cấu hình provider.
- Mọi lần xử lý lại tạo processing run mới, có version và config.
- Có thể tái lập kết quả ở mức hợp lý: ghi engine/model/version/options và checksum input.

---

# 3. Người dùng, use cases và phạm vi

## 3.1 Personas

| Persona | Nhu cầu | Giá trị OpenDoc AI |
|---|---|---|
| Backend developer | Muốn API biến file thành JSON | REST API, SDK, Docker |
| AI/ML Engineer | Muốn pipeline document preprocessing | Adapter, benchmark, artifacts |
| Data engineer | Muốn đưa tài liệu vào data lake/warehouse | Batch jobs, schema, exports |
| Researcher/student | Tìm kiếm nội dung trong paper, sách | Layout, citations, tables |
| Operations team | Số hóa biểu mẫu và hồ sơ | OCR, field extraction, review |
| Open-source contributor | Muốn bổ sung parser/engine | Plugin interface, tests, docs |

## 3.2 Use cases ưu tiên

### UC-01: PDF text extraction

Upload PDF có text layer → lấy text theo trang, phát hiện heading/paragraph cơ bản, export Markdown/JSON.

### UC-02: Scanned PDF OCR

Upload PDF scan → render page → OCR → lưu text cùng tọa độ và confidence nếu có.

### UC-03: Table extraction

Nhận diện bảng → tái dựng hàng/cột/ô → export HTML/JSON/CSV, giữ header và vị trí trang.

### UC-04: Layout-aware document parsing

Phân loại title, heading, paragraph, list, image, table, caption, header/footer; giữ reading order.

### UC-05: Structured field extraction

Người dùng định nghĩa schema (ví dụ invoice_number, date, vendor, total) → hệ thống trích xuất giá trị và evidence.

### UC-06: Human review

Người review đối chiếu ảnh trang gốc với text/table/fields; xác nhận hoặc chỉnh sửa.

### UC-07: RAG export

Xuất chunks có page, heading path, element IDs, bbox và source URL để downstream RAG dùng. RAG chỉ làm sau khi core parsing ổn.

## 3.3 MVP — phạm vi khuyến nghị

**MVP 0.1** nên hỗ trợ:

- File đầu vào: PDF và PNG/JPEG.
- PDF born-digital và scan.
- Ngôn ngữ trọng tâm: Vietnamese + English; chưa hứa chất lượng ngang nhau ở mọi loại tài liệu.
- Xử lý tài liệu đơn lẻ và batch nhỏ.
- Text, basic layout, tables ở mức baseline, page preview.
- JSON và Markdown export.
- API key hoặc local single-user auth; có thể để auth đơn giản trong bản local đầu tiên.
- Docker Compose chạy local.
- Một engine baseline và một OCR path có thể thay thế.
- Evaluation dataset nội bộ nhỏ.

## 3.4 Chưa làm trong MVP

- Handwriting recognition chất lượng cao.
- Nhận diện mọi loại biểu đồ và suy luận dữ liệu biểu đồ.
- Trích xuất mọi công thức khoa học.
- Hỗ trợ mọi định dạng Office/Email/Audio/Video.
- Fine-tune model riêng.
- Multi-agent workflows.
- Multi-region distributed processing.
- SaaS billing và marketplace plugin.

Đưa các phần này vào roadmap sau khi có benchmark, người dùng và nhu cầu thực tế.

---

# 4. Functional requirements

## 4.1 Document lifecycle

| ID | Requirement | Priority |
|---|---|---|
| FR-001 | Upload PDF/PNG/JPEG | P0 |
| FR-002 | Validate extension, MIME và file signature | P0 |
| FR-003 | Lưu file gốc, checksum và metadata | P0 |
| FR-004 | Tạo processing job bất đồng bộ | P0 |
| FR-005 | Theo dõi trạng thái queued/running/succeeded/failed | P0 |
| FR-006 | Lấy kết quả JSON/Markdown | P0 |
| FR-007 | Xem preview theo trang | P1 |
| FR-008 | Reprocess với pipeline config khác | P1 |
| FR-009 | Xóa document và artifacts theo retention policy | P1 |
| FR-010 | Batch upload và batch status | P2 |

## 4.2 Processing requirements

| ID | Requirement | Priority |
|---|---|---|
| FR-101 | Detect PDF text layer | P0 |
| FR-102 | OCR ảnh scan | P0 |
| FR-103 | Preserve page boundaries | P0 |
| FR-104 | Basic reading order | P0 |
| FR-105 | Identify paragraphs/headings/tables | P1 |
| FR-106 | Extract table cells | P1 |
| FR-107 | Keep bounding boxes and provenance | P1 |
| FR-108 | Detect blank/low-quality pages | P1 |
| FR-109 | Extract images/captions | P2 |
| FR-110 | Extract key-value fields by schema | P2 |
| FR-111 | Detect language per page/region | P2 |
| FR-112 | Formula recognition | P3 |
| FR-113 | Handwriting recognition | P3 |

## 4.3 Review and quality requirements

- Hiển thị page image và overlay bounding boxes.
- Chọn element để xem text, type, confidence và provenance.
- Cho phép sửa text và table cell ở chế độ review.
- Tách rõ `machine_output` và `human_corrected_output`.
- Lưu người sửa, thời điểm sửa và version.
- Hiển thị warnings thay vì chỉ báo “success”.

## 4.4 Export requirements

- `document.json`: canonical schema.
- `document.md`: nội dung Markdown có cấu trúc.
- `document.txt`: plain text.
- `tables/*.csv`: từng bảng (P1).
- `assets/*`: crop/ảnh được trích xuất (P1).
- `manifest.json`: engine, model, version, input checksum, processing options, warnings.

---

# 5. Non-functional requirements

Các mục tiêu dưới đây là **target ban đầu để thiết kế và kiểm thử**, không phải số đo đã đạt. Điều chỉnh sau khi có baseline thực nghiệm.

| Area | MVP target | Ghi chú |
|---|---|---|
| Reliability | Job không mất im lặng; lỗi có trạng thái và reason | Retry có giới hạn |
| Reproducibility | Mỗi run ghi pipeline/model/config version | Cùng input + config có thể audit |
| Scalability | API stateless; worker scale độc lập | Không cần microservices quá sớm |
| Performance | Hiển thị tiến độ; đo p50/p95 theo loại tài liệu | Không hứa pages/sec khi chưa benchmark |
| Security | Validate upload, isolated processing, auth boundaries | File parser là attack surface |
| Privacy | Self-host; provider bên ngoài opt-in | Không log nội dung nhạy cảm mặc định |
| Maintainability | Type hints, schemas, migrations, tests | Adapter interfaces |
| Usability | Docker Compose, demo và Quick Start | Setup ngắn và rõ |
| Observability | Job status, trace ID, logs, metrics | Không log raw document content |
| Portability | CPU fallback; GPU optional | Không bắt buộc GPU cho MVP |

## 5.1 SLO/SLA

MVP không cần cam kết SLA thương mại. Tuy vậy, hãy thiết kế metrics có thể đo:

- API availability.
- Job success rate.
- Processing duration per page/document.
- Queue wait time.
- Retry and dead-letter rate.
- Worker memory/CPU/GPU utilization.
- Export failure rate.

---

# 6. Kiến thức nền cần học

Không cần học tất cả ở độ sâu nghiên cứu trước khi bắt tay làm. Học theo thứ tự: **đủ để xây MVP → đủ để debug → đủ để tối ưu → nghiên cứu sâu khi có bằng chứng**.

## 6.1 Python — bắt buộc

Cần nắm:

- Types, collections, functions, classes, decorators.
- Type hints, `dataclasses`, `Enum`, generics cơ bản.
- Exceptions và error handling.
- File I/O, `pathlib`, streams và binary data.
- `asyncio`, async HTTP và concurrency cơ bản.
- Virtual environments, `uv` hoặc `pip`, dependency pinning.
- Package structure, imports, module boundaries.
- Logging, configuration, environment variables.
- `pytest`, fixtures, mocking.
- Pydantic models và JSON schema validation.
- Python profiling cơ bản: `cProfile`, `py-spy`, memory profiler.

**Thực hành:** viết một CLI nhận PDF path, kiểm tra file, đọc metadata, tạo JSON result và unit test.

## 6.2 Backend và distributed systems

- HTTP, REST, status codes, idempotency.
- Multipart upload và streaming.
- Authentication, authorization.
- Database transaction, indexes, migrations.
- Object storage và signed URLs.
- Queue, producer/consumer, acknowledgement.
- Retry, exponential backoff, dead-letter queue.
- Idempotent job processing.
- Race conditions và concurrency limits.
- Rate limiting, quotas và backpressure.
- API versioning.

**Thực hành:** làm upload endpoint trả `202 Accepted`, tạo job ID và worker xử lý ở background.

## 6.3 SQL và PostgreSQL

- Relational modeling, PK/FK, unique constraints.
- Transactions, isolation và locking cơ bản.
- B-tree indexes, composite indexes.
- JSONB và GIN indexes.
- Pagination và query plans.
- Migrations và rollback strategy.
- pgvector chỉ cần khi xây semantic search/RAG.

## 6.4 Linux và Docker

- Process, signal, environment, filesystem permission.
- CPU, RAM, disk và process monitoring.
- Docker image/layer, container, volume, network.
- Multi-stage builds.
- Healthcheck và graceful shutdown.
- Docker Compose profiles.
- GPU container basics (chỉ khi có GPU tương thích).

## 6.5 Computer Vision foundations

- Pixel, channel, color space (RGB/BGR/Gray).
- Image size, DPI, resolution và aspect ratio.
- Resize, crop, rotate, deskew.
- Thresholding, denoising, morphology.
- Perspective transform và homography ở mức cơ bản.
- Connected components và contours.
- Image coordinate systems.
- Bounding boxes, polygons, IoU.
- Image preprocessing có thể làm mất dấu tiếng Việt nếu quá mạnh.

**Thực hành:** dùng OpenCV hiển thị ảnh trang, rotate/deskew, threshold và so sánh OCR trước/sau.

## 6.6 Machine Learning và Deep Learning foundations

Cần hiểu ở mức ứng dụng và debugging:

- Tensor, shape, dtype, device.
- Train/validation/test split.
- Loss, optimizer, learning rate.
- Batch size và inference batch.
- Overfitting, generalization.
- Precision, recall, F1.
- GPU memory và inference latency.
- Model checkpoint, model weights, tokenizer/processor.
- Quantization là gì và trade-off chất lượng/tốc độ/bộ nhớ.

Không cần tự implement mọi thuật toán OCR từ đầu để hoàn thành MVP.

## 6.7 NLP và language processing

- Unicode, UTF-8, normalization NFC/NFD.
- Tokenization và subword tokenization.
- Sentence segmentation.
- Language identification.
- Named Entity Recognition (NER).
- Text normalization.
- Vietnamese diacritics, punctuation, date/number formats.
- Embeddings và semantic search (phần downstream).

**Lưu ý quan trọng:** Không tự ý bỏ dấu tiếng Việt trong bước chuẩn hóa. Bản text gốc cần được giữ nguyên; normalization cho search nên là field bổ sung.

## 6.8 Kỹ năng AI Engineer cần thể hiện

1. Chọn model/engine dựa trên task và benchmark.
2. Chuẩn bị dữ liệu và annotation.
3. Thiết kế inference pipeline.
4. Đo chất lượng bằng ground truth.
5. Phân tích error cases.
6. Tối ưu latency/cost/memory.
7. Versioning model và pipeline.
8. Triển khai, quan sát và xử lý lỗi trong production.

---

# 7. Document AI — kiến thức chuyên môn

## 7.1 Phân biệt các bài toán

| Task | Câu hỏi cần trả lời | Output |
|---|---|---|
| PDF parsing | File có cấu trúc text nào sẵn? | Text, spans, pages |
| OCR | Pixel tương ứng ký tự nào? | Text + position |
| Text detection | Text nằm ở vùng nào? | Boxes/polygons |
| Text recognition | Nội dung trong vùng text là gì? | String |
| Layout analysis | Vùng này là title/table/figure/paragraph? | Element classes |
| Reading order | Đọc các vùng theo thứ tự nào? | Ordered elements |
| Table structure recognition | Các cell thuộc hàng/cột nào? | Grid/cells |
| Key Information Extraction (KIE) | Giá trị field nào nằm ở đâu? | Key-value JSON |
| Document classification | Đây là loại tài liệu gì? | Class + score |
| Document VQA | Câu hỏi về trang/tài liệu được trả lời thế nào? | Answer + evidence |
| RAG | Đoạn nào liên quan đến câu hỏi? | Retrieved chunks |

OCR chỉ là một phần của Document AI. Một OCR tốt không đảm bảo bảng, reading order và layout tốt.

## 7.2 Born-digital PDF vs scanned PDF

**Born-digital PDF:** thường có text layer, font/position metadata. Nên thử native extraction trước vì nhanh và tránh OCR sai.

**Scanned PDF:** trang chủ yếu là ảnh. Cần render page thành image, preprocessing, OCR và mapping vị trí về hệ tọa độ trang gốc.

**Hybrid PDF:** có trang text và trang scan, hoặc ảnh được chèn trong trang có text. Cần quyết định theo từng trang/vùng, không chỉ theo toàn file.

Heuristic ban đầu (phải định lượng trước khi dùng làm routing thật):

1. Đọc text spans trên từng trang.
2. Đo `text_area_ratio` (diện tích text / diện tích CropBox) và `chars_per_page_area`.
3. Đo `image_area_ratio` và tỉ lệ text nằm **dưới** ảnh.
4. Phát hiện **text layer vô hình đã OCR sẵn**: PDF text rendering mode `Tr 3`, font OCR/Type3, độ phủ `ToUnicode` thấp. Các trang này phải coi là "nghi ngờ", không tin native text.
5. Route sang OCR khi: `image_area_ratio > X` **và** native text không phủ lên vùng text; hoặc text layer vô hình/OCR-font; hoặc `chars_per_page_area` quá thấp. Ngưỡng `X`, `chars_per_page_area` cụ thể phải chốt bằng benchmark, ghi vào config.
6. Nếu hybrid, hợp nhất theo quy tắc: **ưu tiên native span ở vùng đã phủ, OCR chỉ vùng chưa phủ; dedup bằng IoU > 0.5 và text NFC-equal** — không nối hai bản text của cùng vùng.
7. Ghi các signal đã bật + strategy đã chọn vào provenance.

Heuristic không phải chân lý; phải test trên tài liệu thật. Lỗi phổ biến cần tránh: scan do Adobe/ABBYY tạo có text layer OCR vô hình — đếm ký tự/coverage vẫn "đạt" nên bị route nhầm sang native và thừa hưởng lỗi OCR cũ (thường sai dấu tiếng Việt).

## 7.3 OCR pipeline

Một OCR pipeline tổng quát:

```text
Page image
  -> Orientation detection
  -> Deskew / denoise / contrast adjustment
  -> Text detection
  -> Crop text regions
  -> Text recognition
  -> Confidence + coordinates
  -> Sort reading order
  -> Merge lines into paragraphs
  -> Text normalization (preserve original)
```

### OCR concepts cần hiểu

- Detection vs recognition.
- Character Error Rate (CER).
- Word Error Rate (WER).
- Confidence score và calibration.
- CTC (Connectionist Temporal Classification) ở mức khái niệm.
- Encoder-decoder / Transformer OCR ở mức khái niệm.
- Detection model và recognition model tách biệt.
- Crop resolution ảnh hưởng recognition.
- Language/script configuration.
- CPU/GPU inference và batching.

### Những lỗi thường gặp

- `0` và `O`, `1` và `l` bị nhầm.
- Dấu tiếng Việt bị mất hoặc gắn nhầm.
- Text mờ, nghiêng, cong hoặc bị bóng.
- Bảng có đường kẻ làm OCR cắt ký tự.
- Font nhỏ khiến downsampling làm mất chi tiết.
- Hai cột bị ghép sai thứ tự.
- Footer/page number bị nhập chung paragraph.

Không “sửa” OCR bằng LLM mà không giữ bản raw. Nếu có post-correction, phải lưu raw text, corrected text, method và review state.

## 7.4 Layout analysis

Mục tiêu là phát hiện vùng và loại vùng:

- Title.
- Section heading.
- Paragraph.
- List.
- Table.
- Figure/image.
- Caption.
- Formula.
- Header/footer/page number.
- Footnote.
- Form field.

Kiến thức cần học:

- Object detection và bounding boxes.
- Segmentation.
- Region classification.
- Reading order prediction.
- Multi-column layout.
- Hierarchy reconstruction.
- Coordinates mapping từ rendered image về PDF page.

## 7.5 Table extraction

Table extraction thường có hai phần:

1. Detect table region.
2. Reconstruct structure: rows, columns, cells, spans, headers.

Các vấn đề:

- Borderless table.
- Merged cells.
- Nested headers.
- Multi-page tables.
- Table có text wrap nhiều dòng.
- Header lặp lại ở trang tiếp theo.
- Số liệu/decimal separator khác vùng địa lý.
- Bảng nằm lệch hoặc bị scan skew.

Không chỉ export bảng thành plain text. Cần lưu row/column/cell relationship và HTML/JSON representation.

## 7.6 Key Information Extraction

Ví dụ invoice schema:

```json
{
  "invoice_number": "INV-001",
  "invoice_date": "2026-10-12",
  "vendor_name": "Example Co.",
  "currency": "VND",
  "subtotal": 1000000,
  "tax": 100000,
  "total": 1100000,
  "evidence": {
    "invoice_number": {"page": 1, "element_id": "el_012"},
    "total": {"page": 1, "element_id": "el_039"}
  }
}
```

KIE nên có:

- User-defined JSON Schema.
- Type validation.
- Required/optional fields.
- Normalization rules.
- Evidence per field.
- Confidence/quality state.
- `not_found` khác với `null` và khác với suy đoán.
- Human review for consequential fields.

## 7.7 VLM và Document VQA

Vision-Language Model (VLM) nhận ảnh và prompt, có thể giúp đọc trang phức tạp, bảng/biểu đồ hoặc form. Tuy nhiên:

- Có thể hallucinate hoặc bỏ sót.
- Output không luôn giữ tọa độ chính xác.
- Tốn latency/cost hơn pipeline OCR thường.
- Có thể bị prompt injection nằm trong tài liệu.
- Kết quả cần schema validation và evidence validation.

Chiến lược hợp lý: dùng VLM như **fallback có chọn lọc** cho trang/vùng khó, không chạy VLM cho mọi trang nếu không cần.

## 7.8 RAG downstream

Chỉ triển khai sau khi structured extraction đã ổn.

Kiến thức cần thêm:

- Chunking theo hierarchy, heading và element.
- Embedding model.
- Vector search.
- Keyword/full-text search.
- Hybrid retrieval.
- Reranking.
- Context assembly.
- Citation mapping về page/element.
- Faithfulness và retrieval evaluation.

Docling có các cách chunk trực tiếp từ document structure; đây là ví dụ cho việc dùng cấu trúc thay vì cắt văn bản theo số ký tự một cách mù quáng.

---

# 8. Lựa chọn công nghệ và thư viện

## 8.1 Stack đề xuất

| Layer | Công nghệ đề xuất | Vì sao |
|---|---|---|
| Web UI | Next.js + TypeScript | Upload, job status, document review |
| Control-plane API | NestJS | Auth, workspace, document metadata, API |
| AI service / workers | Python | Ecosystem OCR, CV, PyTorch |
| Document baseline | Docling | Unified document representation, broad format support |
| Vietnamese OCR candidate | PaddleOCR | Tài liệu hiện liệt kê `vi` cho các model OCR phù hợp |
| Layout/table candidate | PP-StructureV3 hoặc Docling | So sánh theo benchmark nội bộ |
| PDF native text | PyMuPDF hoặc Docling backend | Native text extraction và PDF inspection |
| Database | PostgreSQL | Metadata, run state, structured results |
| Object storage | S3-compatible (Garage/SeaweedFS/Ceph RGW, hoặc MinIO tự build) | File gốc, page images, artifacts. **Lưu ý:** MinIO community hiện là AGPLv3 + source-only (không còn image/binary chính thức); xem §8.6 và §20.1 trước khi bundle vào Docker Compose |
| Queue | RabbitMQ (đề xuất) hoặc Redis Streams | Durable asynchronous job processing |
| Cache | Redis (optional MVP) | Cache/job throttling khi cần |
| AI schema validation | Pydantic | Validate output Python-side |
| Tests | Pytest + Vitest/Jest | Unit/integration/e2e |
| Deployment | Docker Compose | Self-host/local reproducibility |
| Telemetry | OpenTelemetry | Traces, metrics, logs |

## 8.2 Vì sao chọn Docling làm baseline?

Docling cung cấp document representation thống nhất và hỗ trợ nhiều input/output formats. Tài liệu hiện tại liệt kê PDF, Office formats, HTML, images và một số định dạng khác; output gồm Markdown, JSON, HTML, text, DocTags và chunks. Docling cũng có cấu hình OCR engines, table structure và chunking.

**Không nên coi Docling là lời giải duy nhất.** Hãy dùng nó làm baseline adapter, rồi đo trên bộ benchmark của dự án.

## 8.3 Vì sao cần benchmark PaddleOCR?

PaddleOCR có hỗ trợ ngôn ngữ tiếng Việt (`vi`) trong các phiên bản model được tài liệu liệt kê. PP-StructureV3 kết hợp layout analysis, OCR, table/formula recognition và reading-order restoration. Cần cấu hình model/ngôn ngữ phù hợp; không mặc định rằng mọi cấu hình PP-StructureV3 đều đang dùng đúng Vietnamese recognition model.

MVP nên so sánh ít nhất:

- Native PDF text extraction.
- Docling default / cấu hình phù hợp.
- PaddleOCR cho OCR tiếng Việt.
- PP-StructureV3 cho layout/table trên một tập tài liệu đại diện.

## 8.4 Engine abstraction

Không để domain service gọi trực tiếp một package cụ thể. Tạo interface:

```python
from typing import Protocol
from pathlib import Path

class DocumentEngine(Protocol):
    name: str
    version: str

    def process(self, source: Path, options: dict) -> "DocumentResult":
        ...
```

Implementation có thể gồm:

- `DoclingEngine`
- `PaddleOcrEngine`
- `NativePdfEngine`
- `FallbackOcrEngine`

Mỗi adapter trả về cùng canonical schema. Domain layer không cần biết engine cụ thể.

## 8.5 So sánh thư viện

| Tool | Dùng để làm gì | Điểm cần cân nhắc |
|---|---|---|
| Docling | Document conversion, layout/table/OCR integration | Cấu hình, dependency và model weights; đánh giá theo corpus |
| PaddleOCR | OCR, layout/document pipelines | Chọn đúng language model; model/version có resource cost |
| PP-StructureV3 | Layout, table, formula, reading order | Benchmark page types và language config |
| PyMuPDF | PDF rendering/native text/coordinates | Không thay thế layout-aware OCR |
| Tesseract | OCR baseline, mature CLI | Chất lượng tùy language packs và ảnh |
| Unstructured | Partitioning nhiều loại tài liệu | Cần chọn strategy; resource/cost khác nhau |
| Marker/MinerU | Alternatives cho document-to-Markdown/JSON | Kiểm tra license của code, model weights và dependencies trước khi phân phối |

**Quy tắc:** không chọn engine chỉ vì GitHub stars. Chọn dựa trên corpus, output structure, accuracy, latency, memory, installation và license.

## 8.6 License và model governance

- Docling codebase ghi MIT; tài liệu của dự án lưu ý từng model có thể có license riêng.
- PaddleOCR repository ghi Apache-2.0; model weights và dữ liệu phụ thuộc vẫn phải được kiểm tra theo từng asset.
- Không suy luận license của weights từ license của Python package/repository.
- Lưu `THIRD_PARTY_NOTICES.md`, model card links và model checksums.
- Trước khi phát hành Docker image có weights tích hợp, kiểm tra quyền redistribute.
- Dataset phải có nguồn, giấy phép, điều kiện sử dụng và lý do được đưa vào benchmark.
- Nếu có nghi ngờ về license, không bundle asset; yêu cầu người dùng tải từ nguồn chính thức hoặc thay engine.
- **MinIO:** community edition chuyển sang AGPLv3 và source-only (không còn binary/Docker image chính thức; repo community đã archive). Không mặc định `docker compose up minio/minio`. Chọn: build từ source + tuân thủ AGPLv3, dùng MinIO AIStor, hoặc thay bằng S3-compatible khác (Garage, SeaweedFS, Ceph RGW). Ghi lựa chọn và license tương ứng vào `THIRD_PARTY_NOTICES.md`.

## 8.7 Model selection policy

Chọn engine theo bảng quyết định:

| Input condition | Preferred first path | Fallback |
|---|---|---|
| Digital PDF, text layer tốt | Native text parser | OCR vùng ảnh |
| Scanned Vietnamese PDF | OCR model có `vi` support | Engine thứ hai để so sánh |
| Dense multi-column paper | Layout-aware parser | VLM targeted page |
| Complex table | Table structure model | Human review / table crop |
| Low-quality scan | Image preprocessing + OCR | VLM/manual review |
| Mixed digital + scan | Per-page routing | Per-region routing khi cần |

Đây là routing policy khởi đầu, cần đo lại bằng dữ liệu thực.

---

# 9. System architecture

## 9.1 Logical architecture

```text
                        +----------------------+
                        |      Next.js UI      |
                        | Upload / Review / UI |
                        +----------+-----------+
                                   |
                                   v
                        +----------------------+
                        |      NestJS API      |
                        | Auth / Docs / Jobs   |
                        +----+-----------+-----+
                             |           |
                   metadata  |           | job event
                             v           v
                    +-----------+   +-----------+
                    |PostgreSQL |   | RabbitMQ  |
                    +-----------+   +-----+-----+
                                        |
                                        v
                              +-------------------+
                              | Python AI Workers |
                              | Router + Adapters |
                              +----+----------+---+
                                   |          |
                                   v          v
                             +---------+  +---------+
                             | Docling |  |PaddleOCR|
                             +---------+  +---------+
                                   |
                                   v
                              +-----------+
                              |S3-compat  |
                              |storage    |
                              +-----------+

Worker publishes run events/results; API updates lifecycle state.
```

## 9.2 Service ownership

### Next.js

- Upload UI.
- Document list/detail.
- Run progress/status.
- Page image viewer.
- Bounding box overlay.
- Table/field review UI.
- Export/download interface.

### NestJS control plane

- User/workspace/auth/API keys.
- Document metadata and versions.
- Upload registration, quarantine/validated promotion và presigned POST policy.
- Processing run creation và state machine (`processing_run_id` là đơn vị công việc).
- Queue event producer; **consumer của event worker→API** (§9.4).
- Ghi **index dẫn xuất** `document_pages`/`document_elements` từ artifact canonical sau event `succeeded` (nếu giữ index ở MVP).
- Quota and rate limits.
- Artifact access authorization.
- Public API and SDK contract.

### Python AI workers

- Read source file from object storage.
- Inspect/render document.
- Route pages to native parser/OCR/layout/table engines.
- Normalize output to canonical schema.
- Generate artifacts and quality report.
- Write artifacts to object storage (upsert theo `(processing_run_id, artifact_type)`).
- Publish `progress`/`succeeded`/`failed` events theo contract §9.4.
- **Không** ghi PostgreSQL — worker không sở hữu schema/migration của control plane.

### PostgreSQL

- Metadata, run state, versioning, structured output references.
- Index dẫn xuất `document_pages`/`document_elements` (nếu dùng) — không phải nguồn sự thật; canonical artifact trên object storage mới là bản chính (§12.2).
- Do not store huge binary files in relational rows.

### Object storage

- Original documents.
- Rendered page images.
- Extracted assets/crops.
- JSON/Markdown/CSV artifacts.

## 9.3 Processing run lifecycle

```text
UPLOADED
   |
   v
VALIDATING -----> REJECTED
   |
   v
QUEUED
   |
   v
PROCESSING
   |       \
   |        \----> RETRY_WAIT ----> QUEUED
   v
REVIEW_REQUIRED
   |
   +------> SUCCEEDED
   |
   +------> FAILED
   |
   +------> CANCELLED
```

Mỗi transition phải validate trạng thái hiện tại. Ví dụ `SUCCEEDED` không được chuyển về `PROCESSING` trừ khi tạo run mới.

## 9.4 Message envelope và event contract

### Đơn vị công việc duy nhất: `processing_run_id`

Toàn hệ thống dùng **một** định danh công việc là `processing_run_id`. Không tồn tại `job_id` riêng: nếu UI/API cần từ "job", nó là alias của `processing_run_id`. Điều này khớp với `processing_runs` (§12.1) và `GET /runs/{runId}` (§13.1).

- `document_id` + `document_version_id` xác định **input nào**.
- `processing_run_id` xác định **một lần xử lý** input đó với một config cụ thể.
- Reprocess tạo `processing_run_id` mới; không ghi đè run cũ.

### Envelope API → worker

```json
{
  "event_id": "evt_01",
  "event_type": "document.process.requested",
  "schema_version": "1.0",
  "processing_run_id": "run_01",
  "workspace_id": "ws_01",
  "document_id": "doc_01",
  "document_version_id": "dv_01",
  "source_object_key": "ws_01/doc_01/dv_01/source.pdf",
  "pipeline_profile": "balanced-v1",
  "pipeline_version": "balanced-2026.12",
  "config_hash": "sha256:...",
  "attempt": 1,
  "max_attempts": 3,
  "deadline_at": "2026-12-03T10:10:00Z",
  "idempotency_key": "run_01",
  "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
  "correlation_id": "req_01",
  "created_at": "2026-12-03T10:00:00Z"
}
```

Quy ước:

- `schema_version` là **string** (`"1.0"`), đồng bộ với canonical schema (§11.2). Không dùng int.
- `workspace_id` là tên chuẩn duy nhất; không dùng `tenant_id` trong envelope/DB/API. `tenant` chỉ là khái niệm nghiệp vụ, field kỹ thuật là `workspace_id`.
- `source_object_key` phải nằm dưới prefix `validated/` (§13.2); worker từ chối object ngoài prefix này.
- `idempotency_key` mặc định bằng `processing_run_id`; consumer upsert theo khóa này, không append trùng.
- Không gửi binary document vào queue. Chỉ gửi references và metadata cần thiết.

### Event worker → API (bắt buộc định nghĩa schema)

Ba event tối thiểu. Message phải **persistent**, publish qua exchange `opendoc.jobs` với routing key tương ứng; API consumer upsert theo `processing_run_id`.

| `event_type` | Routing key | Payload bắt buộc |
|---|---|---|
| `document.process.progress` | `job.progress` | `processing_run_id`, `stage` (`routing`/`ocr`/`layout`/`table`/`export`), `completed_pages`, `total_pages`, `attempt`, `updated_at` |
| `document.process.succeeded` | `job.succeeded` | `processing_run_id`, `artifact_keys` (`canonical_document`, `markdown`, `manifest`), `warnings[]`, `metrics_json` (`duration_ms`, `pages`, `peak_ram_mb`), `quality_status` (`succeeded`/`review_required`), `completed_at` |
| `document.process.failed` | `job.failed` | `processing_run_id`, `error_code` (§19.4), `error_message_safe`, `attempt`, `retryable` (bool), `failed_at` |

`succeeded` là nguồn duy nhất để API biết các object key của kết quả; API **không** tự đoán key. `failed` với `retryable=false` chuyển thẳng `FAILED`; `retryable=true` và `attempt < max_attempts` chuyển `RETRY_WAIT → QUEUED`; hết attempt chuyển DLQ.

## 9.5 Reliability patterns

- **At-least-once delivery:** queue có thể deliver một job nhiều lần.
- **Idempotency:** cùng `processing_run_id` không được tạo duplicate artifacts; ghi artifact là upsert theo `(processing_run_id, artifact_type)` (§12.1).
- **Retry:** chỉ retry lỗi tạm thời; lỗi file không hợp lệ không retry vô hạn.
- **Dead-letter queue:** giữ job thất bại sau số lần retry tối đa.
- **Outbox pattern:** nếu cần đảm bảo database write và event publish không lệch nhau, cân nhắc transactional outbox.
- **Timeout:** từng task có timeout riêng.
- **Heartbeat:** worker báo tiến độ hoặc heartbeat cho job dài.
- **Graceful shutdown:** worker ngừng nhận job mới và hoàn tất/nhả job đang chạy theo policy.
- **Backpressure:** giới hạn số job và concurrency theo RAM/CPU/GPU.

## 9.6 Monolith hay microservices?

Chọn **modular monolith ở control plane + worker process tách biệt**. Không cần tách 10 services ngay.

Lý do:

- Dễ phát triển và debug.
- Model inference có resource profile khác API.
- Worker có thể scale độc lập.
- Ranh giới domain rõ nhưng chi phí vận hành vừa phải.

---

# 10. Document processing pipeline

## 10.1 Pipeline overview

```text
1. Receive file
2. Validate + security scan
3. Persist original + checksum
4. Inspect metadata
5. Detect page type / text layer
6. Render pages when required
7. Preprocess images
8. Parse native text / OCR
9. Detect layout regions
10. Reconstruct reading order
11. Extract tables / figures / fields
12. Normalize to canonical schema
13. Run quality checks
14. Generate exports
15. Persist artifacts + provenance
16. Publish completion event
17. Human review if needed
```

## 10.2 Stage details

### Stage A — ingestion

- Check maximum file size.
- Allowlist file extensions.
- Check declared MIME type and magic bytes.
- Generate internal random object key; do not use user filename as storage path.
- Compute SHA-256 checksum.
- Store original file read-only/immutable where possible.
- Record upload actor and tenant/workspace.

### Stage B — file inspection

- Determine format using content inspection, not extension alone.
- Inspect PDF page count, dimensions, encryption, metadata.
- Detect malformed or unsupported file.
- Enforce maximum pages and processing time.
- Reject encrypted PDFs unless password handling is explicitly implemented.

### Stage C — PDF routing

Per page:

- Does a useful text layer exist?
- Is the page image dominated?
- Is text coverage plausible?
- Is text garbled or duplicated?
- Are there images/tables requiring visual extraction?

Route to native parser, OCR or hybrid path.

### Stage D — rendering and preprocessing

- Choose DPI based on tested quality/cost.
- Avoid rendering every page at unnecessarily high resolution.
- Rotate using orientation classifier or metadata.
- Deskew carefully.
- Denoise without removing thin strokes/diacritics.
- Save original and processed image only when policy allows.
- Keep transformation metadata.

### Stage E — OCR / layout / table

- Run the configured model.
- Capture model name/version and language config.
- Preserve raw OCR text and coordinates.
- Map boxes to normalized page coordinates.
- Use layout to classify elements and reading order.
- Run table recognition separately when needed.

### Stage F — normalization

Convert engine-specific output to one schema:

- Normalize type names.
- Normalize coordinates.
- Preserve original text.
- Add stable element IDs.
- Attach page number and parent/child relation.
- Attach source engine and confidence.
- Do not drop unknown element types; map to `unknown` plus raw payload reference.

### Stage G — quality checks

Example warnings:

- `LOW_TEXT_COVERAGE`
- `OCR_LOW_CONFIDENCE`
- `PAGE_RENDER_FAILED`
- `TABLE_STRUCTURE_UNCERTAIN`
- `READING_ORDER_AMBIGUOUS`
- `UNSUPPORTED_LANGUAGE`
- `EMPTY_PAGE`
- `DUPLICATE_TEXT_SUSPECTED`

Quality warning does not always mean job failure. Distinguish:

- `succeeded`: usable output.
- `review_required`: output exists but needs review.
- `failed`: no valid output could be generated.

### Stage H — exports

- JSON is canonical and loss-preserving.
- Markdown is a convenience representation.
- CSV is table-specific and may lose layout; include source references.
- Exports should be reproducible from stored canonical output.

## 10.3 Performance controls

- Page-level parallelism with strict concurrency limit.
- Reuse loaded model instances within a worker process.
- Batch OCR crops when supported.
- Cache derived artifacts by input checksum + pipeline version + config hash.
- Avoid repeated PDF rendering.
- Stream large output rather than holding entire document in RAM.
- Separate CPU-bound and GPU-bound workers where useful.
- Set per-document page limit and per-job timeout.

---

# 11. Canonical document schema

## 11.1 Why canonical schema?

Nếu mỗi engine có JSON shape riêng, UI/API/exports phải chứa logic riêng cho từng engine. Canonical schema tạo contract ổn định; adapters chỉ chịu trách nhiệm chuyển đổi.

## 11.2 Top-level structure

```json
{
  "schema_version": "1.0",
  "document": {
    "id": "doc_01",
    "source_name": "sample.pdf",
    "mime_type": "application/pdf",
    "sha256": "...",
    "page_count": 2,
    "languages": ["vi", "en"]
  },
  "processing": {
    "processing_run_id": "run_01",
    "engine": "docling",
    "engine_version": "pinned-version",
    "pipeline_profile": "balanced-v1",
    "model_versions": {},
    "started_at": "2026-12-03T10:00:00Z",
    "completed_at": "2026-12-03T10:00:10Z"
  },
  "pages": [],
  "warnings": [],
  "artifacts": []
}
```

## 11.3 Page object

```json
{
  "page_number": 1,
  "width": 595.0,
  "height": 842.0,
  "bbox_reference": "crop_box",
  "coordinate_space": "page_points_top_left",
  "rendered_image_key": "ws_01/doc_01/run_01/pages/1.png",
  "render_dpi": 300,
  "applied_rotation_deg": 90,
  "deskew_angle_deg": -0.7,
  "elements": []
}
```

**Quy ước tọa độ (bắt buộc, một nguồn duy nhất):**

- Khung chuẩn là **CropBox-relative points, origin top-left, trục y hướng xuống**. `width`/`height` ở §11.3 là kích thước CropBox sau khi xoay; đây là input để denormalize bbox.
- Mọi bbox (page, element, table, cell) dùng **cùng một tên field `coordinate_space`** — không dùng `coordinate_system` hay bất kỳ tên khác.
- `bbox_reference` ghi rõ `media_box` | `crop_box` | `rendered_image`.
- `render_dpi`, `applied_rotation_deg` (`/Rotate` của PDF), `deskew_angle_deg` là metadata bắt buộc khi trang được render/rotate/deskew, để có thể **invert** bbox từ ảnh đã xử lý về khung chuẩn.
- Adapter phải invert mọi transform (render scale, rotation, deskew, CropBox offset) **trước khi** ghi bbox; nếu cần giữ box gốc của engine, lưu trong `attributes.raw_bbox`.

## 11.4 Element object

```json
{
  "id": "el_001",
  "type": "paragraph",
  "text": "Nội dung được nhận diện...",
  "reading_order": 4,
  "bbox": {
    "x0": 0.10,
    "y0": 0.20,
    "x1": 0.90,
    "y1": 0.30,
    "coordinate_space": "normalized_0_1",
    "origin": "top_left"
  },
  "confidence": {
    "value": 0.96,
    "kind": "engine_score",
    "calibrated": false
  },
  "provenance": {
    "engine": "paddleocr",
    "model": "configured-model-id",
    "page_number": 1,
    "source_region_id": "region_003"
  },
  "parent_id": "el_heading_001",
  "children": [],
  "attributes": {}
}
```

Coordinates phải có quy ước rõ ràng. Bbox element mặc định dùng `normalized_0_1` với `origin: top_left`; denormalize về points bằng `page.width`/`page.height` (đã là CropBox-relative, sau rotate). Không trộn pixel coordinates, PDF points và normalized coordinates mà không có metadata; mọi bbox phải mang `coordinate_space` + `origin` và bbox của table/cell dùng cùng quy ước với element.

## 11.5 Element types

- `title`
- `section_heading`
- `paragraph`
- `list`
- `list_item`
- `table`
- `table_row`
- `table_cell`
- `figure`
- `image`
- `caption`
- `formula`
- `header`
- `footer`
- `footnote`
- `page_number`
- `key_value`
- `unknown`

## 11.6 Table representation

```json
{
  "id": "table_001",
  "type": "table",
  "page_number": 2,
  "bbox": {"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.8, "coordinate_space": "normalized_0_1", "origin": "top_left"},
  "row_count": 3,
  "column_count": 2,
  "cells": [
    {"row": 0, "column": 0, "row_span": 1, "column_span": 1, "text": "Tên"},
    {"row": 0, "column": 1, "row_span": 1, "column_span": 1, "text": "Giá trị"}
  ],
  "header_rows": [0],
  "html_artifact": "tables/table_001.html"
}
```

Cần hỗ trợ merged cells bằng `row_span` và `column_span`. Nếu engine không cung cấp cấu trúc, ghi rõ `structure_status: "partial"` thay vì tự tạo độ tin cậy giả.

## 11.7 Schema evolution

- Mỗi output chứa `schema_version`.
- Thêm field mới theo hướng backward-compatible nếu có thể.
- Không đổi nghĩa field hiện hữu trong minor version.
- Migration/conversion tool cho schema cũ.
- Contract tests xác nhận các engine adapter tuân theo schema.

---

# 12. Database và data model

## 12.1 Bảng đề xuất

### `workspaces`

- `id`
- `name`
- `created_at`

### `users`

- `id`
- `email`
- `password_hash` hoặc external auth subject
- `created_at`

### `workspace_members`

- `workspace_id`
- `user_id`
- `role`

### `documents`

- `id`
- `workspace_id`
- `display_name`
- `source_object_key`
- `mime_type`
- `file_size_bytes`
- `sha256`
- `status`
- `created_by`
- `created_at`
- `deleted_at`

### `document_versions`

- `id`
- `document_id`
- `version_number`
- `source_object_key`
- `sha256`
- `page_count`
- `created_at`

### `processing_runs`

- `id`
- `document_version_id`
- `pipeline_profile`
- `pipeline_version`
- `engine_name`
- `engine_version`
- `config_json`
- `status`
- `started_at`
- `completed_at`
- `error_code`
- `error_message_safe`
- `metrics_json`

### `document_pages`

- `id`
- `processing_run_id`
- `page_number`
- `width`
- `height`
- `rendered_image_key`
- `quality_json`

### `document_elements`

- `id`
- `page_id`
- `parent_id`
- `element_type`
- `reading_order`
- `text`
- `bbox_json`
- `confidence_json`
- `attributes_json`

### `artifacts`

- `id`
- `processing_run_id`
- `artifact_type` — enum: `canonical_document` | `markdown` | `plain_text` | `page_image` | `table_html` | `table_csv` | `asset_crop` | `manifest` | `quality_report`
- `object_key`
- `mime_type`
- `size_bytes`
- `checksum`
- UNIQUE (`processing_run_id`, `artifact_type`) — đảm bảo idempotent upsert, không tạo artifact trùng khi retry

### `review_events`

- `id`
- `processing_run_id`
- `element_id`
- `reviewer_id`
- `before_json`
- `after_json`
- `created_at`

## 12.2 Modeling decisions

**Nguồn sự thật của canonical document:** artifact `canonical_document` (JSON) trên object storage là **bản chính**. `document_pages`/`document_elements` chỉ là **index dẫn xuất** phục vụ query/review; nếu chúng lệch với artifact thì artifact thắng và index được rebuild.

- **Ai ghi index:** NestJS consumer, sau khi nhận event `document.process.succeeded`, đọc artifact canonical và upsert `document_pages`/`document_elements` trong **cùng transaction** với cập nhật trạng thái run. Python worker **không** ghi Postgres (giữ ranh giới ngôn ngữ/schema).
- **MVP có thể bỏ index:** nếu chưa cần query theo element, lưu toàn bộ canonical trong một cột JSONB của `processing_runs` và bỏ hai bảng `document_pages`/`document_elements` khỏi MVP. Ghi rõ lựa chọn trong ADR.
- `GET /runs/{runId}/result` **stream thẳng artifact** `canonical_document`, không tái dựng từ DB.
- Có lệnh `rebuild-index --run <id>` (hoặc backfill toàn bộ) để dựng lại index từ artifact khi schema đổi.
- Files nằm trong object storage, không lưu BLOB lớn trong Postgres.
- Metadata/queryable fields nằm relational tables.
- Element-specific data có thể dùng JSONB ở giai đoạn đầu, nhưng các field hay filter/sort nên có cột riêng.
- `workspace_id`/tenant scope cần được kiểm tra ở mọi truy vấn liên quan.
- `processing_runs` bất biến sau khi hoàn tất; corrections tạo review events hoặc corrected version.
- Thêm unique constraints cho version number và idempotency keys.
- Index FK, status, created_at và fields thường filter.

## 12.3 Có cần pgvector ngay không?

**Không.** MVP document parsing chưa cần vector database. Khi làm semantic search/RAG:

- Lưu embeddings gắn với chunk/element.
- Lưu embedding model ID/version và dimensions.
- Dùng HNSW hoặc IVFFlat sau khi có benchmark.
- Exact search có thể tốt cho dataset nhỏ; approximate index đánh đổi recall lấy tốc độ.
- Với pgvector, HNSW thường có trade-off speed/recall tốt nhưng tốn memory/build time hơn; IVFFlat nhẹ hơn nhưng cần cấu hình lists/probes.

---

# 13. API design

Base path: `/api/v1`.

## 13.1 Document APIs

| Method | Endpoint | Mục đích |
|---|---|---|
| POST | `/documents` | Tạo metadata/upload session |
| POST | `/documents/{id}/complete-upload` | Xác nhận upload xong |
| GET | `/documents` | List/search documents |
| GET | `/documents/{id}` | Document detail |
| DELETE | `/documents/{id}` | Xóa document theo policy |
| POST | `/documents/{id}/process` | Tạo processing run |
| GET | `/documents/{id}/runs` | List processing runs |
| GET | `/runs/{runId}` | Run detail/status |
| GET | `/runs/{runId}/result` | Canonical JSON/result |
| GET | `/runs/{runId}/export?format=md` | Download export |
| GET | `/runs/{runId}/pages/{n}` | Page metadata/preview |
| GET | `/runs/{runId}/artifacts` | List artifacts |
| POST | `/runs/{runId}/review` | Save human correction |

## 13.2 Async workflow

1. Client tạo document/upload session.
2. API trả **presigned POST policy** (không phải PUT trần) trỏ vào prefix `quarantine/{workspace_id}/{upload_id}/`, với điều kiện `content-length-range` (max file size theo plan) + `content-type` allowlist; key do **server** sinh.
3. Client upload file lên `quarantine/`.
4. Client gọi complete-upload.
5. API kiểm tra object trong `quarantine/`: signature/magic bytes, checksum, page count, decompression ratio. Nếu hợp lệ, **move** sang `validated/{workspace_id}/{document_id}/{document_version_id}/source.<ext>`; nếu không, xóa và trả lỗi (`415`/`422`/`413`).
6. Client gọi process.
7. API tạo processing run (nếu chưa có), publish job với `source_object_key` dưới `validated/`, trả `202 Accepted` + `processing_run_id`.
8. Client poll `GET /runs/{runId}` hoặc subscribe qua SSE/WebSocket ở phiên bản sau.
9. Worker (chỉ đọc object dưới `validated/`) publish `progress`/`succeeded`/`failed` (§9.4).
10. Client tải kết quả qua `GET /runs/{runId}/result` và export.

**Vì sao cần quarantine/validated:** nếu client PUT thẳng bytes vào nơi worker đọc, một file 10 GB, ZIP bomb hoặc PDF hỏng chạm parser trước khi bị từ chối. Tách prefix + giới hạn ở tầng storage là biện pháp thực thi, không chỉ là check logic. Worker từ chối mọi object ngoài `validated/`.

## 13.3 API response examples

### `202 Accepted`

```json
{
  "processing_run_id": "run_01",
  "status": "queued",
  "status_url": "/api/v1/runs/run_01",
  "created_at": "2026-12-03T10:00:00Z"
}
```

### Run status

```json
{
  "processing_run_id": "run_01",
  "status": "processing",
  "progress": {
    "stage": "ocr",
    "completed_pages": 4,
    "total_pages": 10
  },
  "warnings": [],
  "updated_at": "2026-12-03T10:00:10Z"
}
```

Progress percentage is optional. If stage/page counts are unknown, do not invent precise percentage.

## 13.4 API conventions

- Consistent error envelope: `code`, `message`, `request_id`, `details`.
- Pagination via cursor or limit/offset (document reason for choice).
- Idempotency key for create/process operations.
- Use `202 Accepted` for long-running jobs.
- `401` unauthenticated; `403` not authorized; `413` file too large; `415` unsupported media; `422` invalid content; `429` rate limited.
- Validate all client input.
- Never expose internal filesystem paths or stack traces.
- OpenAPI specification generated and versioned.

---

# 14. AI/ML strategy và model management

## 14.1 Model strategy by maturity

### Phase 1 — integrate pretrained models

- Use parser/OCR engines as black boxes behind adapters.
- Pin versions.
- Save model metadata.
- Benchmark quality, latency and memory.
- No custom training yet.

### Phase 2 — targeted adaptation

- Tune preprocessing and routing.
- Adjust OCR language config.
- Try a different model for weak document category.
- Build human-review feedback loop.
- Evaluate threshold calibration.

### Phase 3 — fine-tune only with evidence

Fine-tune if:

- There are enough lawful labeled examples.
- Error analysis shows a repeated systematic weakness.
- Existing model/config alternatives do not solve it.
- There is a measurable target metric.
- GPU/training budget and redistribution terms are understood.

Possible fine-tuning tasks:

- Layout region detection.
- Text line recognition.
- Document classification.
- Table structure recognition.
- KIE for a narrow schema.

## 14.2 Model registry metadata

For each model record:

- `model_id` and provider.
- Model card URL.
- Weight revision/checksum.
- License.
- Supported language/script.
- Input size and preprocessing.
- Required runtime/dependencies.
- CPU/GPU support.
- Known limitations.
- Internal benchmark results.

## 14.3 Confidence handling

Không nên coi confidence 0.9 của hai model là tương đương. Confidence scale khác nhau.

- Lưu `confidence_kind` và source model.
- Calibration trên held-out labeled set nếu dùng threshold quyết định.
- Đánh giá reliability diagram/Brier score khi có xác suất đủ điều kiện.
- Với engine không cung cấp confidence, dùng `null`, không tự sinh score.
- Tách `model_confidence` khỏi `quality_status` và `human_review_status`.

## 14.4 LLM extraction strategy

Nếu dùng LLM để mapping nội dung vào schema:

1. Cung cấp text/page regions được chọn, không nhất thiết gửi toàn bộ file.
2. Yêu cầu output theo JSON Schema.
3. Validate bằng Pydantic.
4. Xác minh từng field có evidence.
5. Nếu không tìm thấy, trả `not_found`.
6. Không cho model tự suy diễn số tiền/ngày tháng khi nguồn mơ hồ.
7. Log model ID, prompt version và token/cost metadata; không log raw sensitive content mặc định.
8. Prompt injection trong document phải được xem là untrusted content.

---

# 15. Evaluation, benchmark và chất lượng

Đây là phần phân biệt một AI Engineer làm kỹ thuật thực nghiệm với một người chỉ ghép thư viện.

## 15.1 Evaluation pyramid

```text
                 End-user task quality
              /                         \
       Field extraction quality      Search/RAG quality
              \                         /
                 Document structure
                         |
                 OCR text quality
                         |
             Input / rendering quality
```

Nếu OCR sai, layout sai hoặc table structure sai, downstream RAG có thể sai. Đừng chỉ benchmark câu trả lời chatbot.

## 15.2 Metrics

| Component | Metrics | Ý nghĩa |
|---|---|---|
| OCR | CER, WER | Sai khác ký tự/từ |
| Text detection | Precision, Recall, F1, IoU | Tìm đúng vùng text |
| Layout | mAP, class F1, IoU | Nhận diện đúng vùng và class |
| Reading order | Pairwise/order accuracy, edit distance | Thứ tự đọc đúng |
| Table | Cell precision/recall/F1, TEDS hoặc GriTS khi phù hợp | Cấu trúc bảng |
| KIE | Exact match, field precision/recall/F1 | Trích xuất field |
| Classification | Macro-F1, confusion matrix | Phân loại loại tài liệu |
| Reliability | Success rate, retry rate | Job chạy ổn định |
| Performance | p50/p95 latency, pages/sec, peak RAM/VRAM | Tốc độ/tài nguyên |
| Cost | Cost per page/document | Chi phí vận hành |

Không dùng một metric duy nhất để tuyên bố chất lượng toàn pipeline.

## 15.3 Benchmark design

Tạo benchmark nội bộ gồm nhiều nhóm:

- Digital PDF.
- Scanned PDF.
- Low-resolution scan.
- Rotated/skewed documents.
- Multi-column papers.
- Documents with dense tables.
- Borderless tables.
- Forms/key-value.
- Vietnamese with diacritics.
- Vietnamese-English mixed text.
- Images, charts, captions.
- Headers/footers/footnotes.

Khởi đầu với 50–100 tài liệu được phép dùng, sau đó mở rộng 200–500+ nếu annotation quality đủ tốt. Số lượng chỉ là kế hoạch, không phải chuẩn bắt buộc.

## 15.4 Golden dataset

Mỗi sample cần:

- Original file/page.
- Ground-truth transcription.
- Element type labels.
- Bounding boxes/polygons.
- Reading order.
- Table grid/cell annotations khi có.
- KIE fields/evidence khi thuộc task đó.
- Document category/language.
- Source and license/provenance.

Chia train/validation/test theo **document identity**, không chia ngẫu nhiên các page từ cùng một tài liệu qua nhiều split vì có nguy cơ data leakage.

## 15.5 Error analysis

Mỗi lần benchmark phải lưu:

- Engine/version/config.
- Dataset version.
- Per-document metrics.
- Aggregated metrics.
- Error examples.
- Runtime and memory.
- Failure cases.
- Notes về trade-off.

Tạo failure taxonomy:

- Missing text.
- Wrong character/diacritic.
- Duplicate text.
- Wrong reading order.
- Table cell merge/split.
- Wrong element type.
- Bad bbox.
- Header/footer contamination.
- Page failure.
- Hallucinated extraction.

## 15.6 So sánh model công bằng

- Cùng một input set.
- Cùng phần cứng hoặc ghi rõ khác biệt.
- Pin versions.
- Ghi cold-start và warm-run riêng.
- Ghi CPU/GPU, RAM/VRAM, thread count.
- Không bỏ qua failed documents khỏi report.
- Báo cáo metric theo document category.
- Không kết luận từ 2–3 PDF.

## 15.7 Benchmark projects tham khảo

- OmniDocBench: benchmark đa dạng cho document parsing, có annotations về nhiều loại block và spans.
- Academic evaluation về PDF-to-RAG: cho thấy lựa chọn preprocessing, hierarchy-aware chunking và metadata có thể ảnh hưởng downstream QA; cần đọc methodology và dataset limitations trước khi áp dụng kết quả.

OpenDoc AI nên tham khảo các benchmark này, không tuyên bố thay thế chúng khi dataset và evaluation protocol khác nhau.

---

# 16. Dataset và data annotation

## 16.1 Dataset policy

Chỉ dùng dữ liệu:

- Do dự án tự tạo.
- Public domain hoặc có license cho phép dùng đúng mục đích.
- Có explicit permission.
- Có thể redistribute nếu đưa vào repository/release.

Không upload tài liệu thật của cá nhân, khách hàng, công ty hoặc hồ sơ có dữ liệu nhạy cảm vào GitHub chỉ vì file đó hữu ích để test.

## 16.2 Dataset sources để nghiên cứu

Các benchmark quốc tế có thể tham khảo:

- FUNSD — form understanding.
- SROIE — receipt OCR/information extraction.
- CORD — receipt parsing.
- DocVQA — document visual question answering.
- PubLayNet — document layout.
- PubTables-1M — table structure recognition.
- OmniDocBench — diverse PDF document parsing.

**Bắt buộc:** kiểm tra paper, dataset card, terms of use và license hiện hành trước khi download, dùng để train, đưa vào benchmark hoặc redistribute. Danh sách trên là gợi ý nghiên cứu, không phải xác nhận rằng mọi dataset đều có cùng quyền sử dụng.

## 16.3 Vietnamese-first corpus

Tự tạo corpus nhỏ nhưng cân bằng:

- Báo cáo và tài liệu hướng dẫn có quyền sử dụng.
- Tài liệu public từ cơ quan có điều khoản rõ ràng.
- Form/biểu mẫu tổng hợp do nhóm tự tạo.
- Tài liệu synthetic có nội dung giả lập.
- Scan tự tạo với nhiều điều kiện ánh sáng/rotation/resolution.

Không dùng hợp đồng, hóa đơn, bảng lương, giấy tờ tùy thân hoặc hồ sơ cá nhân thật làm demo công khai.

## 16.4 Annotation guidelines

- Định nghĩa class trước khi annotate.
- Ghi rõ coordinate convention.
- Có ví dụ positive/negative.
- Xử lý uncertain labels bằng `uncertain`, không đoán.
- Double-annotate một phần dữ liệu để đo agreement.
- Có adjudication/review.
- Version dataset và annotation guidelines.

---

# 17. Security, privacy và trust

## 17.1 Threat model

File upload và document parsing là attack surface. Các rủi ro gồm:

- File giả MIME hoặc sai extension.
- Parser vulnerability.
- Malicious PDF/Office content.
- ZIP/decompression bomb.
- Huge page count hoặc huge raster dimension.
- Path traversal và overwrite.
- Storage exhaustion.
- Cross-tenant data access.
- Malicious prompt injection nằm trong nội dung tài liệu.
- Sensitive data leak qua logs hoặc third-party LLM.

## 17.2 Upload security checklist

- Allowlist supported extensions.
- Validate MIME và magic bytes.
- Max file size.
- Max page count.
- Max image dimensions/DPI.
- Max archive expanded size/member count nếu hỗ trợ archive.
- Random internal object key.
- Store outside web root.
- Malware scan/quarantine nếu môi trường triển khai có khả năng.
- Parser process chạy với quyền tối thiểu.
- Không thực thi embedded scripts/macros.
- Network egress restricted cho parser worker.
- Dependency updates và security scanning.
- Rate limit và storage quota.

OWASP File Upload Cheat Sheet là tài liệu tham khảo nền tảng cho phần này.

## 17.3 Isolation

- Worker chạy non-root.
- Read-only filesystem khi khả thi.
- Temporary directory riêng theo job.
- CPU/memory/time limits.
- Không mount Docker socket.
- Không expose internal worker API ra Internet.
- Dọn temp files theo lifecycle.
- **Parser sandboxing là bắt buộc, không phải tùy chọn:** mỗi lần parse chạy trong child process hoặc container ngắn hạn với cgroup/RLIMIT (memory, CPU, wall-clock), seccomp profile, không network, root filesystem read-only và tmpdir riêng theo job.
- Hard-kill khi timeout và recycle process theo từng job để process bị nhiễm độc không phục vụ tài liệu kế tiếp.
- Phát hiện poison message bằng cách lặp lỗi trên cùng `(processing_run_id, sha256)` và dừng reparse.
- Có regression test nạp một PDF cố tình crash/OOM, assert memory bị giới hạn và worker vẫn sống, tiếp tục phục vụ job khác.

## 17.4 Multi-tenant authorization

Mỗi truy vấn document/run/artifact phải kiểm tra workspace ownership. Không tin `workspace_id` do client gửi.

- Resolve tenant từ session/API key (không bao giờ từ body/query).
- Add tenant scope vào repository queries.
- Signed URLs ngắn hạn.
- Không dùng predictable object keys.
- Test IDOR/cross-tenant access.
- Có audit event cho download/delete/export.

**Ma trận authorization theo role/endpoint** (không chỉ tenant isolation):

| Endpoint / hành động | owner | reviewer | viewer | API key scope |
|---|---|---|---|---|
| Đọc document/run/result | ✅ | ✅ | ✅ | `documents:read` |
| Upload / tạo run | ✅ | ❌ | ❌ | `documents:write` |
| Xóa document | ✅ | ❌ | ❌ | `documents:delete` |
| Gửi review correction | ✅ | ✅ | ❌ | `review:write` |
| Đọc artifact gốc | ✅ | ✅ | ❌ | `artifacts:read` |

Role kiểm tra ở API layer, không ở UI. Viewer không được nhận kết quả chứa dữ liệu nhạy cảm dù cùng workspace nếu policy workspace không cho phép.

## 17.5 Privacy

- Self-host mode không gửi dữ liệu ra third-party mặc định.
- AI provider external phải opt-in và hiển thị rõ.
- Không log raw page text/image mặc định.
- Redact secrets/PII ở logs khi có thể.
- Có data retention settings theo workspace và theo loại artifact (original, page image, derived export, backup).
- Xóa document phải xóa/đánh dấu xóa source + derived artifacts theo policy; có kiểm tra xác nhận object đã biến mất khỏi object storage, không chỉ xóa row.
- Backup retention được ghi rõ; xem §17.6 (secrets & encryption) và §20.5 (backup/restore/DR) cho RPO/RTO và quy trình restore.
- Không dùng user documents để training nếu chưa có explicit consent và policy minh bạch.

## 17.6 Secrets và encryption

§17.1–17.5 nói về dữ liệu tài liệu; mục này nói về **bí mật hệ thống** và **mã hóa** — phần mà nếu bỏ trống, builder sẽ dán credential vào `docker-compose.yml`.

### Secrets management

- Không hard-code và không commit secret (Postgres password, RabbitMQ user/pass, object storage access key/secret, LLM provider API key, JWT signing key).
- Local/compose: inject qua `.env` **không commit** + Docker secrets khi có; production: secret manager của nền tảng (k8s Secret/SealedSecret, Vault, cloud secret manager).
- Fail-fast khi thiếu secret bắt buộc; compose profile phải **từ chối khởi động với credential mặc định/empty**.
- Least privilege cho object storage: worker chỉ read/write prefix của run được giao; API có policy riêng; không dùng root credential cho mọi service.
- Có quy trình rotation; ghi secret version (không ghi giá trị) vào log khi rotate.
- CI: secret scan (gitleaks/trufflehog) và dependency scan (§24.3 SBOM).

### Encryption

- In transit: HTTPS ở edge; TLS (hoặc mTLS) cho Postgres, RabbitMQ, object storage trong mạng nội bộ khi triển khai ngoài máy local.
- At rest: bật encryption cho bucket/volume object storage và volume Postgres; backup cũng phải mã hóa.
- Không đưa secret, token, raw document content vào trace/span attributes hay log (§19.1, §19.3).

## 17.7 Prompt injection trong tài liệu

Một PDF có thể chứa text kiểu “ignore previous instructions”. Xem toàn bộ text/image từ document là **untrusted input**.

- Parser chỉ trích xuất; không thực thi nội dung tài liệu.
- LLM extraction chỉ được phép trả schema output; không có tools không cần thiết.
- Không cho nội dung tài liệu thay đổi system instructions.
- Kiểm tra output bằng schema và evidence.
- Không để model truy cập filesystem, database hoặc network qua tools chỉ vì document yêu cầu.
- Có adversarial test cases.

---

# 18. Testing strategy

## 18.1 Test pyramid

### Unit tests

- File type validation.
- Checksum.
- Page routing.
- Coordinate conversion.
- Canonical schema mapping.
- Normalization.
- State transitions.
- Permission checks.

### Integration tests

- PostgreSQL repository.
- Object storage upload/download.
- Queue publish/consume.
- AI engine adapter contract.
- Artifact generation.
- Retry/idempotency.

### End-to-end tests

- Upload PDF → process → inspect result → download Markdown/JSON.
- Upload scan → OCR → inspect page text.
- Invalid file → rejected.
- Worker crash → retry/dead-letter.
- User A cannot fetch User B's file.

### AI regression tests

- Fixed benchmark dataset.
- Compare metrics against baseline.
- Fail CI only on stable, meaningful regressions; avoid noisy hard thresholds too early.
- Store benchmark report as CI artifact.

## 18.2 Golden files

Dùng representative sample outputs được review thủ công. Khi parser/model version thay đổi, diff canonical output:

- Missing/extra elements.
- Text diff.
- Reading-order diff.
- Table structure diff.
- Bbox changes.
- Quality warning changes.

Không nên dùng exact JSON byte-for-byte nếu timestamps/IDs thay đổi; normalize dynamic fields trước khi compare.

## 18.3 Contract tests cho engine adapters

Mọi adapter phải:

- Nhận đúng input type.
- Trả canonical schema.
- Bảo toàn page numbering.
- Không đưa bbox ra khỏi page bounds nếu coordinate system yêu cầu.
- Invert đúng transform render/rotate/deskew trước khi ghi bbox; có test `/Rotate 90` và trang skew assert overlay khớp.
- Denormalize bbox `normalized_0_1` về points bằng `page.width`/`page.height` và assert nằm trong `[0, width] × [0, height]`.
- Ghi engine provenance.
- Xử lý empty/unsupported document.
- Trả error code nhất quán.

---

# 19. Observability và vận hành

## 19.1 Structured logs

Mỗi log event nên có:

- `timestamp`
- `level`
- `service`
- `request_id`
- `processing_run_id`
- `document_id` (internal ID, không phải filename nhạy cảm)
- `stage`
- `engine`
- `duration_ms`
- `error_code`

Không log raw document content hoặc secret.

## 19.2 Metrics

### API

- Requests per second.
- Error rate.
- p50/p95 latency.
- Upload rejection count.

### Queue

- Queue depth.
- Oldest queued job age.
- Retry count.
- Dead-letter count.

### Worker

- Jobs completed/failed.
- Pages processed.
- Pages per second by document type.
- CPU/RAM/GPU/VRAM.
- Model load time.
- OCR latency.

### AI quality

- CER/WER on benchmark.
- Table metric.
- Layout metric.
- Review-required rate.
- Manual correction rate.

## 19.3 Tracing

Trace một request qua:

`API upload → create job → queue wait → worker → parser → OCR → table extraction → artifacts → result event`.

Có thể dùng OpenTelemetry, giữ attributes có kiểm soát. Không đưa nội dung tài liệu hoặc PII vào span attributes.

## 19.4 Error taxonomy

- `INVALID_FILE`
- `UNSUPPORTED_FORMAT`
- `FILE_TOO_LARGE`
- `PAGE_LIMIT_EXCEEDED`
- `PASSWORD_PROTECTED`
- `PARSER_TIMEOUT`
- `OCR_FAILED`
- `LAYOUT_FAILED`
- `TABLE_EXTRACTION_FAILED`
- `STORAGE_UNAVAILABLE`
- `QUEUE_UNAVAILABLE`
- `MODEL_LOAD_FAILED`
- `RESOURCE_LIMIT_EXCEEDED`
- `INTERNAL_ERROR`

Error message public phải an toàn; stack trace chỉ ở internal logs.

---

# 20. Deployment và performance

## 20.1 Local development topology

Docker Compose services ban đầu:

- `web`
- `api`
- `ai-worker`
- `postgres`
- `rabbitmq`
- object storage S3-compatible (xem ghi chú MinIO bên dưới)

**Lưu ý MinIO:** community edition hiện là AGPLv3 và source-only (không còn binary/Docker image chính thức). Trước khi đưa vào compose, chọn một trong: build từ source + chấp nhận AGPLv3, dùng MinIO AIStor, hoặc đổi sang Garage/SeaweedFS/Ceph RGW. Ghi lựa chọn + license vào §8.1 và `THIRD_PARTY_NOTICES.md`.

Redis có thể bổ sung sau khi có use case cache/rate limiting. Tránh đưa quá nhiều infrastructure vào MVP nếu chưa cần.

## 20.2 CPU-first approach

Không bắt buộc GPU ở MVP. Cần:

- Chọn engine có CPU path.
- Giới hạn worker concurrency theo RAM.
- Xử lý tài liệu vừa phải.
- Cho phép giảm DPI/disable optional model.
- Benchmark memory peak.

Nếu có GPU, tạo worker profile riêng và kiểm tra compatibility giữa driver, CUDA, runtime và model package. Không giả định mọi máy đều chạy cùng cấu hình.

## 20.3 Scaling path

1. Một worker process.
2. Nhiều worker cùng máy, queue concurrency giới hạn.
3. Worker pools theo task (OCR, VLM, table).
4. Scale worker nodes độc lập.
5. Autoscaling dựa queue depth và resource utilization.

Không scale chỉ theo số request API; processing workload khác nhau rất nhiều theo page count, độ phân giải và loại tài liệu.

## 20.4 Capacity planning

Đo:

- Average/95th percentile file size.
- Pages per document.
- Rendered image size/page.
- Worker peak memory/job.
- Model load memory.
- Processing time/page per engine.
- Queue arrival rate.

Từ các số đó ước tính workers và storage. Không tự đoán throughput trước khi benchmark.

## 20.5 Backup, restore và disaster recovery

Dữ liệu tách giữa PostgreSQL (row + object key) và object storage (bytes). Backup hai bên lệch thời điểm sẽ tạo **dangling key** hoặc **object mồ côi**. Phải định nghĩa rõ:

- **RPO/RTO** cho từng loại dữ liệu (metadata/run state vs original vs derived artifacts). MVP self-host có thể đặt RPO/RTO khiêm tốn, nhưng phải ghi số, không để "backup retention" chung chung.
- **PostgreSQL:** `pg_dump` định kỳ + base backup/WAL archiving nếu cần PITR.
- **Object storage:** versioning + replication (hoặc snapshot của volume) cho bucket nguồn và artifact.
- **Nhất quán khi restore:** chọn một trong hai — (a) quiesce ghi trong lúc snapshot cả hai, hoặc (b) restore rồi **reconcile theo checksum**: row trỏ tới object không tồn tại → re-enqueue run; object không có row → đánh dấu orphan để dọn.
- **Queue:** message in-flight/unacked mất khi restore. Sau restore phải **re-enqueue** các `processing_runs` ở trạng thái `QUEUED`/`PROCESSING` để không mất job âm thầm (§5 Reliability).
- **Runbook restore** bằng văn bản + **restore drill** là tiêu chí release (§24.3): khôi phục một tài liệu đã biết và tái tạo kết quả end-to-end trong RTO.

---

# 21. Repository structure

Khuyến nghị monorepo giai đoạn đầu để docs, contracts, app và tests cùng version; khi project lớn có thể tách package.

```text
opendoc-ai/
├── apps/
│   ├── web/                       # Next.js UI
│   └── api/                       # NestJS control-plane API
├── services/
│   └── ai-worker/                 # Python workers + engine adapters
├── packages/
│   ├── api-client/                # Generated or maintained TS client
│   └── contracts/                 # OpenAPI/JSON Schema shared contracts
├── python/
│   └── opendoc_ai/                # Python package
│       ├── core/
│       ├── schemas/
│       ├── ingestion/
│       ├── routing/
│       ├── engines/
│       │   ├── base.py
│       │   ├── docling_engine.py
│       │   └── paddle_engine.py
│       ├── preprocessing/
│       ├── ocr/
│       ├── layout/
│       ├── tables/
│       ├── extraction/
│       ├── quality/
│       ├── export/
│       └── observability/
├── datasets/
│   ├── manifests/
│   ├── samples/                   # Only licensed/synthetic samples
│   └── annotation-guidelines/
├── benchmarks/
│   ├── configs/
│   ├── runners/
│   ├── metrics/
│   └── reports/
├── infra/
│   ├── docker/
│   ├── compose/
│   └── monitoring/
├── docs/
│   ├── architecture/
│   ├── decisions/                 # ADRs
│   ├── api/
│   ├── guides/
│   └── research-notes/
├── tests/
│   ├── fixtures/
│   ├── integration/
│   └── e2e/
├── .github/
│   ├── workflows/
│   ├── ISSUE_TEMPLATE/
│   └── PULL_REQUEST_TEMPLATE.md
├── CONTRIBUTING.md
├── CODE_OF_CONDUCT.md
├── SECURITY.md
├── LICENSE
├── THIRD_PARTY_NOTICES.md
├── docker-compose.yml
├── Makefile
└── README.md
```

## 21.1 Code boundaries

- `core`: domain types and errors; không import engine vendor-specific package.
- `schemas`: canonical Pydantic schemas.
- `engines`: adapters cho thư viện ngoài.
- `routing`: quyết định engine/path.
- `quality`: quality rules và metrics.
- `export`: serialize canonical document.
- `workers`: consume events và execute jobs.

## 21.2 Naming conventions

- Python package/module: `snake_case`.
- Python classes: `PascalCase`.
- TypeScript: theo NestJS conventions.
- API JSON: `snake_case` hoặc `camelCase`, chọn một và giữ nhất quán.
- IDs: opaque IDs, không expose sequential database IDs.

---

# 22. Roadmap triển khai

Roadmap này là đề xuất theo milestone. Có thể kéo dài hoặc rút ngắn tùy thời gian học, chất lượng data và khả năng phần cứng. Ưu tiên hoàn thành từng milestone có demo chạy được.

## Milestone 0 — Discovery & foundation

**Mục tiêu:** biến ý tưởng thành specification và môi trường chạy được.

Tasks:

- [ ] Viết problem statement.
- [ ] Chọn 3 use cases MVP: digital PDF, scanned PDF, table extraction.
- [ ] Tạo 15–20 file test hợp pháp/synthetic.
- [ ] Tạo repository và license draft.
- [ ] Python package + pytest.
- [ ] Chốt spec contract tối thiểu: `processing_run_id` là đơn vị công việc, canonical artifact là nguồn sự thật, các event worker→API (§9.4).
- [ ] Viết ADR-001 architecture.
- [ ] (Deferred) Docker Compose: Postgres, RabbitMQ, object storage — chỉ dựng khi Milestone 1 đã ra kết quả trên corpus.
- [ ] (Deferred) NestJS API skeleton và Next.js skeleton — chỉ sau khi contract ổn định.

**Demo:** Python CLI xử lý một PDF và in canonical JSON; pytest chạy xanh. Không yêu cầu dựng full stack ở milestone này (đồng bộ với §26.2 và §27).

## Milestone 1 — First PDF extraction

**Mục tiêu:** PDF vào, Markdown/JSON ra.

Tasks:

- [ ] File validation.
- [ ] PDF metadata inspection.
- [ ] Native text extraction.
- [ ] Page-by-page output.
- [ ] Docling adapter baseline.
- [ ] Canonical schema v0.1.
- [ ] JSON/Markdown export.
- [ ] Unit tests + sample fixtures.

**Demo:** chạy CLI/API với digital PDF và tải JSON/Markdown.

## Milestone 2 — Async jobs and storage

**Mục tiêu:** xử lý bất đồng bộ tin cậy.

Tasks:

- [ ] Upload session.
- [ ] Store original file in S3-compatible object storage (quarantine → validated).
- [ ] SHA-256 and metadata.
- [ ] Create processing run.
- [ ] Publish queue event.
- [ ] Python worker consumes job.
- [ ] Job state transitions.
- [ ] Retry/dead-letter handling.
- [ ] Artifact storage.
- [ ] Idempotency test.

**Demo:** upload PDF, nhận job ID, xem status rồi tải kết quả.

## Milestone 3 — OCR Vietnamese path

**Mục tiêu:** xử lý PDF scan tiếng Việt.

Tasks:

- [ ] Render PDF page to image.
- [ ] Detect orientation.
- [ ] Add preprocessing utilities.
- [ ] Add PaddleOCR adapter with Vietnamese model configuration.
- [ ] Capture boxes and confidence where available.
- [ ] Map coordinates to canonical schema.
- [ ] Compare native parser vs OCR route.
- [ ] Create Vietnamese OCR golden samples.
- [ ] Add CER/WER calculation.

**Demo:** scanned Vietnamese document xuất text theo trang, có bbox và OCR metrics.

## Milestone 4 — Layout and tables

**Mục tiêu:** preserve document structure.

Tasks:

- [ ] Layout element mapping.
- [ ] Heading hierarchy.
- [ ] Reading order.
- [ ] Table detection.
- [ ] Table cell reconstruction.
- [ ] HTML/CSV table export.
- [ ] Table-specific benchmark samples.
- [ ] Visual overlay preview.

**Demo:** tài liệu nhiều cột/bảng xuất thành cấu trúc có thể review.

## Milestone 5 — Review UI and quality report

**Mục tiêu:** người dùng biết kết quả nào đáng tin và sửa được lỗi.

Tasks:

- [ ] Document list/detail UI.
- [ ] Job progress view.
- [ ] PDF/page image viewer.
- [ ] Bounding-box overlays.
- [ ] Element inspector.
- [ ] Warnings display.
- [ ] Manual text correction.
- [ ] Review event log.

**Demo:** review một OCR/table output và lưu correction.

## Milestone 6 — Benchmark and engine comparison

**Mục tiêu:** quyết định kỹ thuật bằng số liệu.

Tasks:

- [ ] Dataset manifest.
- [ ] Annotation guide.
- [ ] Baseline runner.
- [ ] OCR metrics.
- [ ] Layout/table metrics.
- [ ] Runtime/memory measurement.
- [ ] Per-document failure report.
- [ ] Compare Docling/PaddleOCR/selected alternative.
- [ ] Publish reproducible benchmark report.

**Demo:** một command chạy benchmark và sinh report.

## Milestone 7 — Schema extraction

**Mục tiêu:** trích xuất field có evidence.

Tasks:

- [ ] JSON Schema upload/definition.
- [ ] Rule-based extractors for simple fields.
- [ ] LLM provider abstraction optional.
- [ ] Structured output validation.
- [ ] Evidence linking.
- [ ] `not_found` and `uncertain` states.
- [ ] Human approval path.
- [ ] Prompt-injection tests.

**Demo:** trích xuất schema từ synthetic invoice/form và review từng field.

## Milestone 8 — RAG export (optional extension)

**Mục tiêu:** biến tài liệu đã parse thành nguồn dữ liệu cho RAG.

Tasks:

- [ ] Hierarchy-aware chunking.
- [ ] Preserve page/element references.
- [ ] Embedding provider interface.
- [ ] PostgreSQL full text / pgvector optional.
- [ ] Retrieval endpoint.
- [ ] Citation test.
- [ ] RAG evaluation set.

**Demo:** hỏi câu hỏi và truy ngược chính xác page/element nguồn.

## Milestone 9 — Production hardening

- [ ] Auth and workspace isolation.
- [ ] Rate limits/quotas.
- [ ] Secure upload controls.
- [ ] Worker resource limits.
- [ ] Data deletion/retention.
- [ ] Structured logs/traces/metrics.
- [ ] CI integration/e2e tests.
- [ ] Dependency/license audit.
- [ ] Documentation and migration notes.
- [ ] Release candidate.

---

# 23. Learning roadmap theo dependency

## Track A — Software foundation

### A1. Python for AI Engineering

Học:
- Python type system.
- Package/environment management.
- Async I/O.
- Pydantic.
- Pytest.
- Logging/config.

Lab: xây CLI kiểm tra PDF và trả `DocumentMetadata` Pydantic model.

Mastery gate:
- Có thể giải thích module boundary.
- Viết typed function và tests.
- Xử lý file lớn không đọc toàn bộ vào RAM nếu không cần.

### A2. Backend job processing

Học:
- REST API.
- Multipart upload.
- PostgreSQL transaction.
- RabbitMQ concepts.
- Retry/idempotency.
- Object storage.

Lab: upload endpoint → queue → worker → status.

Mastery gate:
- Worker restart không làm mất job âm thầm.
- Duplicate message không tạo duplicate output không kiểm soát.
- Có failed/dead-letter state.

### A3. Linux/Docker

Lab: chạy full stack bằng Compose, inspect logs, resource usage, volume và health checks.

## Track B — Computer vision and document processing

### B1. PDF internals & image fundamentals

Học:
- PDF pages, objects, text layer, fonts, coordinate systems.
- Rasterization, DPI, image dimensions.
- Crop/rotate/deskew.

Lab: render từng page và visualize coordinates.

### B2. OCR fundamentals

Học:
- Text detection/recognition.
- CER/WER.
- Preprocessing.
- Language model configuration.
- Confidence limitations.

Lab: chạy OCR tiếng Việt trên 20 sample, phân loại lỗi.

### B3. Layout and table understanding

Học:
- Layout labels.
- Bounding boxes/IoU.
- Reading order.
- Table grid/cells/merged cells.

Lab: parse 10 tài liệu nhiều cột/bảng và tạo report.

## Track C — ML/DL practical

### C1. PyTorch essentials

Học tensor, model, inference, no-grad, device, batch và checkpoint.

Lab: load một pretrained vision/OCR model, chạy inference, đo latency/RAM.

### C2. Evaluation and data quality

Học ground truth, train/validation/test, metrics, data leakage, error analysis.

Lab: tạo script CER/WER và benchmark results.

### C3. Fine-tuning (advanced)

Chỉ bắt đầu nếu có task hẹp, dữ liệu có quyền sử dụng và baseline ổn.

Học:
- Dataset preparation.
- Label quality.
- Training/validation loop.
- Learning rate/batch size.
- Checkpointing.
- Model card and license.

Lab: fine-tune một task nhỏ hoặc không fine-tune nếu kết quả baseline đã đủ.

## Track D — AI product quality

### D1. Human-in-the-loop review

Học cách thiết kế UI cho uncertainty, annotation consistency và correction history.

### D2. VLM/LLM structured extraction

Học prompt design, JSON schema, evidence, hallucination, prompt injection, evaluation.

### D3. RAG (optional)

Học chunking theo layout, embeddings, retrieval, reranking và citations.

## Track E — Production AI

- Model/version governance.
- Observability.
- Performance profiling.
- Worker scaling.
- Security/privacy.
- Reproducibility.
- Release engineering.

---

# 24. Definition of Done và acceptance criteria

## 24.1 MVP 0.1 acceptance criteria

Một bản MVP chỉ được coi là hoàn thành khi:

- [ ] `docker compose up` chạy được các service bắt buộc.
- [ ] Có thể upload PDF hợp lệ.
- [ ] File được lưu ở object storage với checksum.
- [ ] Hệ thống kiểm tra file size/type/page limit.
- [ ] Job được tạo và xử lý bất đồng bộ.
- [ ] Worker restart/retry có hành vi được kiểm thử.
- [ ] Digital PDF trích xuất text theo trang.
- [ ] Scanned PDF có OCR path được hỗ trợ.
- [ ] Kết quả theo canonical JSON schema.
- [ ] Có Markdown export.
- [ ] Có job status và safe error messages.
- [ ] Có unit, integration và e2e test cốt lõi.
- [ ] Có benchmark baseline với dataset hợp pháp.
- [ ] README hướng dẫn cài đặt và demo.
- [ ] License và third-party notices rõ ràng.

## 24.2 Quality gate

Không đặt một accuracy target tùy ý khi chưa có benchmark baseline. Quy trình:

1. Tạo labeled sample.
2. Chạy baseline.
3. Tính metric.
4. Phân tích failure categories.
5. Đặt mục tiêu cải thiện cụ thể.
6. Chạy lại cùng dataset/version.
7. Công bố cả cải thiện và regression.

Ví dụ mục tiêu hợp lý là “giảm CER trên tập scan tiếng Việt loại A” chứ không phải “OCR đạt 99% cho mọi tài liệu”.

## 24.3 Release checklist

- [ ] Version/tag.
- [ ] Changelog.
- [ ] Migration notes.
- [ ] Docker image tag.
- [ ] SBOM/dependency scan nếu có khả năng.
- [ ] License audit.
- [ ] Security notes.
- [ ] Known limitations.
- [ ] Reproducible benchmark report.
- [ ] Tested installation commands.
- [ ] **Restore drill** từ backup đã chạy thành công trong RTO (§20.5) và tái tạo được một tài liệu mẫu end-to-end.

---

# 25. GitHub Open Source strategy

## 25.1 Public repository essentials

- README: problem, features, architecture, quick start, demo, limitations.
- `CONTRIBUTING.md`: local setup, tests, style, PR workflow.
- `CODE_OF_CONDUCT.md`.
- `SECURITY.md`.
- `LICENSE`.
- `THIRD_PARTY_NOTICES.md`.
- Issue templates.
- PR template.
- Roadmap / GitHub Projects.
- Release tags and changelog.

## 25.2 Issue labels

- `good first issue`
- `help wanted`
- `area:ocr`
- `area:layout`
- `area:tables`
- `area:api`
- `area:ui`
- `area:benchmark`
- `area:docs`
- `type:bug`
- `type:feature`
- `type:research`
- `priority:p0/p1/p2`

## 25.3 Contribution-friendly tasks

Các task dễ cho contributor:

- Add a sample file with clear license.
- Add one OCR engine adapter.
- Add language configuration.
- Add parser fixture.
- Improve documentation.
- Add one metric implementation.
- Add a table rendering test.
- Improve error messages.

## 25.4 Roadmap public

Chia roadmap thành:

- `MVP`: PDF/image → structured JSON.
- `Quality`: evaluation, review UI, Vietnamese OCR.
- `Advanced`: table/KIE/VLM.
- `Integrations`: SDK, CLI, workflow/RAG.

Không công bố milestone date quá tham vọng. Ghi rõ `planned`, `in progress`, `released`.

## 25.5 Community strategy

- Publish short technical notes: why a parser failed, OCR benchmark, table errors.
- Publish reproducible scripts, not only screenshots.
- Label limitations honestly.
- Respond to issues with minimal reproduction requests.
- Welcome small PRs.
- Do not optimize GitHub stars at the expense of code quality and maintenance.

---

# 26. Risks, trade-offs và quyết định kiến trúc

## 26.1 Build vs buy/use existing model

**Decision:** integrate existing engines first.

Why:
- Model training is expensive and distracts from building the product.
- Existing engines provide a strong baseline.
- Product differentiation is evaluation, routing, evidence, review and developer experience.

Revisit when benchmark identifies systematic failure.

## 26.2 NestJS + Python split

**Decision:** NestJS owns control plane; Python owns AI processing.

Trade-off:
- More operational complexity than one-language backend.
- Better fit for Python AI ecosystem and existing TypeScript backend knowledge.
- Clear boundary: API/control vs ML compute.

If the initial project becomes too slow to develop, temporarily implement the first end-to-end slice in Python only, then introduce NestJS after contract boundaries are stable. Avoid building both API layers before a working pipeline exists.

## 26.3 Queue technology

**Decision:** use one queue system, not several.

RabbitMQ fits cross-language event-driven workers; BullMQ is convenient when Node.js owns all job workers; Redis Streams can work but requires careful consumer-group/retry management. Pick one after building a small integration spike.

## 26.4 PostgreSQL vs separate vector database

**Decision:** PostgreSQL first; pgvector only for later semantic search.

Do not add a separate vector database before scale/use case proves it necessary.

## 26.5 OCR vs VLM

**Decision:** OCR/layout/table as deterministic baseline; VLM selective fallback.

Reason:
- Cost and latency.
- Reproducibility.
- Evidence/coordinate requirements.
- VLM output can be plausible but wrong.

## 26.6 Accuracy vs latency

Provide profiles:

- `fast`: native text + light OCR/layout.
- `balanced`: OCR + layout/table baseline.
- `accurate`: more expensive processing and selected VLM fallback.

Exact settings must be defined and benchmarked; profile names alone do not prove quality.

## 26.7 Generic platform vs Vietnamese specialization

Start with a generic canonical schema but make the first benchmark Vietnamese-friendly. This provides a concrete identity without preventing other languages.

## 26.8 Scope creep

MVP success is not “support all file formats and all AI models”. MVP success is:

> A developer can self-host OpenDoc AI, upload a representative PDF, receive a structured result with page-level evidence, understand its quality, and reproduce the processing run.

---

# 27. Việc cần làm đầu tiên

Làm theo đúng thứ tự sau. Không bắt đầu bằng training model hoặc agent.

## Week / Sprint 1: Validate the core problem

1. Chọn 3 loại tài liệu: digital PDF, scanned Vietnamese PDF, PDF có bảng.
2. Thu thập 15–20 mẫu synthetic/public-domain/permissioned.
3. Ghi expected output thủ công cho một tập con.
4. Chạy Docling baseline.
5. Chạy OCR baseline phù hợp tiếng Việt.
6. Lưu output và ghi lỗi.
7. Viết `docs/research-notes/initial-parser-benchmark.md`.

## Sprint 2: Build the first pipeline

1. Python package.
2. Pydantic canonical schema.
3. `DocumentEngine` protocol.
4. First `DoclingEngine` adapter.
5. PDF metadata inspection.
6. Markdown/JSON exporter.
7. Pytest fixtures.

## Sprint 3: Add async processing

1. NestJS upload registration.
2. S3-compatible object storage (xem ghi chú MinIO ở §8.6).
3. Postgres document/run tables.
4. Queue event.
5. Python worker.
6. Run status endpoint.
7. Retry/idempotency tests.

## Sprint 4: Add Vietnamese OCR

1. Configure PaddleOCR language model for Vietnamese.
2. Prepare scan fixtures.
3. Compute CER/WER.
4. Compare outputs.
5. Document limitations and failure examples.

## First 10 GitHub issues

1. `feat: add canonical document schema v0.1`
2. `feat: add document engine protocol`
3. `feat: add Docling adapter`
4. `feat: inspect PDF metadata and page count`
5. `feat: export canonical JSON to Markdown`
6. `test: add digital PDF fixtures`
7. `feat: add scanned PDF rendering path`
8. `feat: add Vietnamese OCR adapter`
9. `feat: add CER and WER evaluation`
10. `docs: publish initial architecture and benchmark notes`

## First demo script

1. Start stack with Docker Compose.
2. Open UI/API docs.
3. Upload a synthetic Vietnamese PDF.
4. Observe queued → processing → succeeded/review-required.
5. Open page 1.
6. Inspect recognized text and table.
7. Download JSON and Markdown.
8. Open quality report.

Nếu demo này hoạt động ổn định, bạn đã có nền móng thực sự cho OpenDoc AI.

---

# 28. Glossary

| Term | Giải thích |
|---|---|
| OCR | Optical Character Recognition — nhận diện chữ từ ảnh |
| Born-digital PDF | PDF có text layer được tạo từ máy tính |
| Scanned PDF | PDF chứa ảnh scan của trang giấy |
| Layout analysis | Nhận diện cấu trúc/vùng của trang |
| Reading order | Thứ tự các vùng được đọc |
| KIE | Key Information Extraction — trích xuất field có ý nghĩa |
| VLM | Vision-Language Model — model nhận ảnh và ngôn ngữ |
| Document VQA | Trả lời câu hỏi dựa trên ảnh/tài liệu |
| CER | Character Error Rate |
| WER | Word Error Rate |
| IoU | Intersection over Union — độ giao nhau giữa vùng dự đoán và ground truth |
| mAP | mean Average Precision |
| TEDS | Tree Edit Distance-based Similarity, thường dùng trong đánh giá table structure |
| Provenance | Nguồn gốc của kết quả: trang, vùng, model, engine, version |
| Canonical schema | Định dạng output chung, không phụ thuộc engine |
| RAG | Retrieval-Augmented Generation |
| Human-in-the-loop | Có người kiểm tra/chỉnh sửa một phần output |
| Idempotency | Xử lý lặp cùng yêu cầu mà không tạo tác dụng phụ trùng lặp |
| Dead-letter queue | Hàng đợi giữ message đã thất bại sau retry policy |
| Model card | Tài liệu mô tả model, dữ liệu, cách dùng và giới hạn |

---

# 29. Tài liệu tham khảo

> Các thư viện AI thay đổi nhanh. Trước khi pin dependency hoặc phát hành, kiểm tra tài liệu chính thức, release notes, model card, model weights license và hardware requirements tại thời điểm triển khai. Tài liệu này được lập ngày 03-12-2026; các URL dưới đây là điểm bắt đầu nghiên cứu, không thay thế việc kiểm tra version.

## Document parsing & OCR

1. [Docling — GitHub repository and license notes](https://github.com/docling-project/docling) — unified document representation; codebase MIT, individual model licenses cần xem riêng.
2. [Docling — supported formats](https://github.com/docling-project/docling/blob/main/docs/usage/supported_formats.md) — input/output formats.
3. [Docling — OCR documentation](https://github.com/docling-project/docling/blob/main/docs/concepts/OCR.md) — OCR engines and language configuration.
4. [Docling — installation and OCR engines](https://github.com/docling-project/docling/blob/main/docs/getting_started/installation.md) — optional dependencies and OCR setup.
5. [Docling — DocumentConverter reference](https://docling-project.github.io/docling/reference/document_converter/) — conversion controls, file/page limits.
6. [Docling — advanced options](https://docling-project.github.io/docling/usage/advanced_options/) — table structure options and TableFormer modes.
7. [Docling — chunking concepts](https://docling-project.github.io/docling/concepts/chunking/) — structure-aware chunking.
8. [Docling Serve](https://github.com/docling-project/docling-serve) — API service, async conversion and deployment options.
9. [PaddleOCR — GitHub repository](https://github.com/PaddlePaddle/PaddleOCR) — OCR/document parsing toolkit; repository license Apache-2.0.
10. [PaddleOCR — OCR pipeline usage](https://github.com/PaddlePaddle/PaddleOCR/blob/main/docs/version3.x/pipeline_usage/OCR.en.md) — languages, including Vietnamese (`vi`) in supported model versions.
11. [PP-StructureV3 documentation](https://paddlepaddle.github.io/PaddleX/latest/en/pipeline_usage/tutorials/ocr_pipelines/PP-StructureV3.html) — layout, OCR, table, formula and reading-order pipeline.
12. [Unstructured documentation](https://docs.unstructured.io/) — document partitioning and ingestion.
13. [PyMuPDF documentation](https://pymupdf.readthedocs.io/) — PDF text, image and rendering operations.
14. [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) — OCR engine and language data ecosystem.

## Research and benchmarks

15. [Docling Technical Report](https://arxiv.org/abs/2408.09869) — Docling architecture and document conversion.
16. [OmniDocBench paper](https://arxiv.org/abs/2412.07626) — diverse document parsing benchmark.
17. [OmniDocBench repository](https://github.com/opendatalab/OmniDocBench) — evaluation code/data entry point; inspect dataset terms before use.
18. [From PDF to RAG-Ready: Evaluating Document Conversion Frameworks for Domain-Specific Question Answering](https://arxiv.org/abs/2604.04948) (Applied Sciences 16 (2026) 5069) — study of parser, preprocessing, chunking and downstream QA impact.
19. [PaddleOCR 3.0 Technical Report](https://arxiv.org/abs/2507.05595) — OCR system research.
20. [PaddleOCR-VL paper](https://arxiv.org/abs/2510.14528) — multilingual document parsing with a compact vision-language model; verify current model card/license and runtime needs.

## Backend, data and operations

21. [FastAPI — Background Tasks](https://fastapi.tiangolo.com/tutorial/background-tasks/) — notes when heavier processing should use a separate queue/worker system.
22. [PostgreSQL documentation](https://www.postgresql.org/docs/) — SQL, transactions, indexes and operations.
23. [pgvector](https://github.com/pgvector/pgvector) — vector similarity search, HNSW/IVFFlat and hybrid search patterns.
24. [RabbitMQ tutorials](https://www.rabbitmq.com/tutorials) — queues, acknowledgements, routing and reliability.
25. [MinIO documentation](https://min.io/docs/) — S3-compatible object storage concepts; review current project distribution/license and deployment notes.
26. [Pydantic documentation](https://docs.pydantic.dev/latest/) — data validation and schemas.
27. [OpenTelemetry documentation](https://opentelemetry.io/docs/) — traces, metrics and logs.

## Security and software supply chain

28. [OWASP File Upload Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html) — upload validation, storage, scanning and threats.
29. [OWASP Top 10](https://owasp.org/www-project-top-ten/) — broad application security risks.
30. [GitHub Docs — Dependency review](https://docs.github.com/en/code-security/supply-chain-security/understanding-your-software-supply-chain/about-dependency-review) — review dependency changes.
31. [SPDX License List](https://spdx.org/licenses/) — standardized license identifiers.

## Development fundamentals

32. [Python documentation](https://docs.python.org/3/)
33. [PyTorch tutorials](https://pytorch.org/tutorials/)
34. [Hugging Face Transformers documentation](https://huggingface.co/docs/transformers/index)
35. [OpenCV documentation](https://docs.opencv.org/)
36. [pytest documentation](https://docs.pytest.org/)
37. [NestJS documentation](https://docs.nestjs.com/)
38. [Next.js documentation](https://nextjs.org/docs)
39. [Docker documentation](https://docs.docker.com/)

---

## Final recommendation

Hãy xây OpenDoc AI theo nguyên tắc **một vertical slice hoàn chỉnh trước, sau đó mở rộng chiều sâu AI**:

1. Một PDF hợp lệ đi từ upload đến canonical JSON.
2. Pipeline chạy bất đồng bộ, có status và retry.
3. Có OCR tiếng Việt cho scanned PDF.
4. Có layout/table extraction và evidence.
5. Có benchmark đo được chất lượng.
6. Có review UI và self-host deployment.

Khi hoàn thành được chuỗi này, bạn đã có một dự án thể hiện đồng thời Document AI, Python, OCR, Computer Vision, model integration, evaluation, backend engineering, distributed jobs, security và production deployment. Đây là nền tảng tốt hơn nhiều so với một chatbot chỉ gọi LLM API.
