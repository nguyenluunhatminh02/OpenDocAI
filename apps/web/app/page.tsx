import Link from 'next/link';
import UploadDropzone from '@/components/UploadDropzone';

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE?.replace(/\/+$/, '') ||
  'http://localhost:8000';

type DocumentItem = {
  document_id: string;
  display_name: string;
  status: string;
  created_at: string;
};

type DocumentsResponse = {
  items: DocumentItem[];
  limit: number;
  offset: number;
};

async function fetchDocuments(): Promise<DocumentsResponse | null> {
  try {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    const res = await fetch(`${API_BASE}/api/v1/documents`, {
      cache: 'no-store',
      signal: controller.signal,
      headers: { 'X-Workspace': 'default' },
    });
    clearTimeout(timeout);
    if (!res.ok) return null;
    return (await res.json()) as DocumentsResponse;
  } catch {
    return null;
  }
}

function formatRelativeTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const diffMs = Date.now() - date.getTime();
  const sec = Math.round(diffMs / 1000);
  if (sec < 60) return 'vua moi';
  const min = Math.round(sec / 60);
  if (min < 60) return `${min} phut truoc`;
  const hr = Math.round(min / 60);
  if (hr < 24) return `${hr} gio truoc`;
  const day = Math.round(hr / 24);
  if (day < 30) return `${day} ngay truoc`;
  return date.toLocaleDateString('vi-VN');
}

function statusLabel(status: string): string {
  switch (status) {
    case 'processed':
      return 'Da xu ly';
    case 'processing':
      return 'Dang xu ly';
    case 'queued':
      return 'Cho xu ly';
    case 'failed':
      return 'Loi';
    case 'uploaded':
      return 'Da tai len';
    default:
      return status;
  }
}

function statusTone(status: string): string {
  switch (status) {
    case 'processed':
      return 'bg-[hsl(var(--color-success)/0.12)] text-[hsl(var(--color-success))]';
    case 'processing':
    case 'queued':
      return 'bg-[hsl(var(--color-warning)/0.15)] text-[hsl(var(--color-warning))]';
    case 'failed':
      return 'bg-[hsl(var(--color-danger)/0.12)] text-[hsl(var(--color-danger))]';
    default:
      return 'bg-[hsl(var(--color-surface-muted))] text-[hsl(var(--color-muted-foreground))]';
  }
}

export default async function HomePage() {
  const data = await fetchDocuments();
  const items = data?.items ?? [];
  const errored = data === null;

  return (
    <main className="min-h-screen">
      <div className="mx-auto max-w-5xl px-4 py-10 sm:px-6 sm:py-14">
        <header className="mb-10">
          <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">
            OpenDoc AI
          </h1>
          <p className="mt-2 text-[hsl(var(--color-muted-foreground))]">
            Tai tai lieu, xu ly va xuat ket qua co cau truc.
          </p>
        </header>

        <section className="mb-10">
          <UploadDropzone />
        </section>

        <section aria-labelledby="documents-heading">
          <div className="mb-4 flex items-baseline justify-between">
            <h2
              id="documents-heading"
              className="text-xl font-semibold tracking-tight"
            >
              Tai lieu
            </h2>
            {!errored && items.length > 0 && (
              <span className="text-sm text-[hsl(var(--color-muted-foreground))]">
                {items.length} {items.length === 1 ? 'tai lieu' : 'tai lieu'}
              </span>
            )}
          </div>

          {errored ? (
            <div
              role="status"
              className="surface flex flex-col items-start gap-2 p-6 text-sm"
            >
              <p className="font-medium">
                Khong the ket noi den may chu.
              </p>
              <p className="muted">
                Kiem tra lai dich vu API tai{' '}
                <code className="rounded bg-[hsl(var(--color-surface-muted))] px-1.5 py-0.5 font-mono text-xs">
                  {API_BASE}
                </code>{' '}
                va thu lai trang.
              </p>
            </div>
          ) : items.length === 0 ? (
            <div className="surface flex flex-col items-center gap-2 p-10 text-center">
              <p className="font-medium">Chua co tai lieu nao.</p>
              <p className="muted text-sm">
                Tai len mot file PDF, PNG hoac JPEG o tren de bat dau.
              </p>
            </div>
          ) : (
            <ul className="grid gap-3 sm:grid-cols-2">
              {items.map((doc) => (
                <li key={doc.document_id}>
                  <Link
                    href={`/documents/${doc.document_id}`}
                    className="surface group block p-4 transition hover:border-[hsl(var(--color-border-strong))] hover:shadow-[var(--shadow-md)] focus-visible:outline-none"
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0 flex-1">
                        <p className="truncate font-medium text-[hsl(var(--color-foreground))] group-hover:text-[hsl(var(--color-primary))]">
                          {doc.display_name || doc.document_id}
                        </p>
                        <p className="mt-1 text-xs text-[hsl(var(--color-muted-foreground))]">
                          {formatRelativeTime(doc.created_at)}
                        </p>
                      </div>
                      <span
                        className={`shrink-0 rounded-full px-2.5 py-0.5 text-xs font-medium ${statusTone(
                          doc.status
                        )}`}
                      >
                        {statusLabel(doc.status)}
                      </span>
                    </div>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </main>
  );
}
