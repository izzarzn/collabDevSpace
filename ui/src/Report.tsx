import { Button, Modal, ModalBody, ModalHeader } from "@ceridianhcm/components";
import type { Content, TDocumentDefinitions } from "pdfmake/interfaces";
import { useState } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, viewUrl } from "./api";
import { formatDate, safeHref, useEvrId } from "./components";

export const REPORTS = [
  { file: "stakeholder_summary.md", title: "Stakeholder Summary", slug: "stakeholder-summary" },
  { file: "dev_report.md", title: "Developer Report", slug: "developer-report" },
] as const;
type Report = (typeof REPORTS)[number];

function ReportBody({ markdown }: { markdown: string }) {
  return (
    <div className="br-report evrBodyText2">
      <Markdown remarkPlugins={[remarkGfm]} components={{
        // Report links point to server files (../raw/...); only https links are clickable.
        a: ({ href, children }) => safeHref(href) ? <a className="evrHyperlink" href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <span>{children}</span>,
        table: ({ children }) => <div className="br-table-wrap"><table className="br-table br-table--static">{children}</table></div>,
      }}>{markdown}</Markdown>
    </div>
  );
}

const token = (name: string, fallback: string) =>
  getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;

// Dayforce brand fonts shipped with the Everest theme: Grotesque for text, Geometric for headings.
// Full literal paths: Vite only bundles new URL(...) assets it can read at build time.
const FONT_FILES = {
  "grot-regular.otf": new URL("../node_modules/@ceridianhcm/theme/dist/fonts/clarikagrot-regular.otf", import.meta.url).href,
  "grot-demibold.otf": new URL("../node_modules/@ceridianhcm/theme/dist/fonts/clarikagrot-demibold.otf", import.meta.url).href,
  "geo-demibold.ttf": new URL("../node_modules/@ceridianhcm/theme/dist/fonts/clarikageo-demibold.ttf", import.meta.url).href,
};
// Clarika has no italic files, so italic text uses the upright style.
const FONTS = {
  ClarikaGrotesque: { normal: "grot-regular.otf", bold: "grot-demibold.otf", italics: "grot-regular.otf", bolditalics: "grot-demibold.otf" },
  ClarikaGeometric: { normal: "geo-demibold.ttf", bold: "geo-demibold.ttf", italics: "geo-demibold.ttf", bolditalics: "geo-demibold.ttf" },
};

async function loadFonts(): Promise<Record<string, string>> {
  const entries = await Promise.all(Object.entries(FONT_FILES).map(async ([name, url]) => {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`Could not load the report font (${res.status}).`);
    const bytes = new Uint8Array(await res.arrayBuffer());
    let binary = "";
    for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    return [name, btoa(binary)] as const;
  }));
  return Object.fromEntries(entries);
}

/** Builds the PDF from the same rendered report, so screen and PDF have the same structure. */
async function downloadPdf(report: Report, runId: string, markdown: string) {
  const [{ default: pdfMake }, vfs] = await Promise.all([import("pdfmake/build/pdfmake"), loadFonts()]);
  const text = token("--evr-content-primary-highemp", "#1f2937");
  const muted = token("--evr-content-primary-lowemp", "#5b6573");
  const headerFill = token("--evr-surfaces-decorative-lowemp-blue", "#ebf8ff");
  const html = new DOMParser().parseFromString(renderToStaticMarkup(<ReportBody markdown={markdown} />), "text/html");

  const inline = (node: Node): Content[] => [...node.childNodes].flatMap((n): Content[] => {
    if (n.nodeType === Node.TEXT_NODE) return [{ text: n.textContent ?? "" }];
    if (!(n instanceof HTMLElement)) return [];
    const inner = inline(n);
    switch (n.tagName) {
      case "STRONG": return [{ text: inner, bold: true }];
      case "EM": return [{ text: inner, italics: true }];
      case "CODE": return [{ text: n.textContent ?? "" }];
      case "A": {
        const href = safeHref(n.getAttribute("href"));
        return [href ? { text: inner, link: href, decoration: "underline" } : { text: inner }];
      }
      case "BR": return [{ text: "\n" }];
      default: return inner;
    }
  });
  const block = (el: Element): Content[] => {
    switch (el.tagName) {
      case "H1": return [{ text: inline(el), style: "h1" }];
      case "H2": return [{ text: inline(el), style: "h2" }];
      case "H3": case "H4": return [{ text: inline(el), style: "h3" }];
      case "P": return [{ text: inline(el), style: "p" }];
      case "UL": return [{ ul: [...el.children].map((li) => ({ text: inline(li) })), style: "p" }];
      case "OL": return [{ ol: [...el.children].map((li) => ({ text: inline(li) })), style: "p" }];
      case "TABLE": {
        const rows = [...el.querySelectorAll("tr")].map((tr, i) =>
          [...tr.children].map((cell) => ({ text: inline(cell), bold: i === 0, fillColor: i === 0 ? headerFill : undefined })));
        if (!rows.length) return [];
        return [{ table: { headerRows: 1, widths: rows[0].map(() => "auto"), body: rows }, layout: "lightHorizontalLines", style: "table" }];
      }
      case "HR": return [{ canvas: [{ type: "line", x1: 0, y1: 0, x2: 515, y2: 0, lineColor: muted }], margin: [0, 6, 0, 6] }];
      default: return [...el.children].flatMap(block);
    }
  };

  const definition: TDocumentDefinitions = {
    pageSize: "A4",
    pageMargins: [40, 64, 40, 48],
    info: { title: `${report.title} · ${runId}` },
    header: { columns: [{ text: "Collaborative DevSpace", bold: true }, { text: report.title, alignment: "right" }], margin: [40, 24, 40, 0], fontSize: 9, color: muted },
    footer: (page, pages) => ({
      columns: [{ text: `${runId} · Generated ${formatDate(new Date().toISOString())}` }, { text: `Page ${page} of ${pages}`, alignment: "right" }],
      margin: [40, 16, 40, 0], fontSize: 8, color: muted,
    }),
    content: [...(html.body.firstElementChild?.children ?? [])].flatMap(block),
    defaultStyle: { font: "ClarikaGrotesque", fontSize: 10, lineHeight: 1.3, color: text },
    styles: {
      h1: { font: "ClarikaGeometric", fontSize: 18, margin: [0, 0, 0, 10] },
      h2: { font: "ClarikaGeometric", fontSize: 13, margin: [0, 14, 0, 6] },
      h3: { font: "ClarikaGeometric", fontSize: 11, margin: [0, 10, 0, 4] },
      p: { margin: [0, 0, 0, 6] },
      table: { fontSize: 9, margin: [0, 4, 0, 10] },
    },
  };
  pdfMake.createPdf(definition, undefined, FONTS, vfs).download(`${runId}-${report.slug}.pdf`);
}

/** A report row: formatted preview in a dialog and a PDF download for stakeholders. */
export function ReportRow({ runId, report }: { runId: string; report: Report }) {
  const id = useEvrId("report");
  const [markdown, setMarkdown] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const load = async () => markdown ?? api.text(viewUrl(runId, report.file)).then((t) => { setMarkdown(t); return t; });
  const run = (action: (t: string) => unknown) => {
    setBusy(true);
    setError(null);
    load().then(action).catch((e: Error) => setError(e.message)).finally(() => setBusy(false));
  };
  return (
    <li className="br-file-row">
      <span className="br-file-row__name evrBodyText2 evrDemiBold">{report.title}</span>
      <span className="br-file-row__actions">
        <Button id={`${id}-view`} size="small" variant="tertiary" startIcon="view" label="Preview" disabled={busy} onClick={() => run(() => setOpen(true))} />
        <Button id={`${id}-pdf`} size="small" variant="tertiary" startIcon="fileDownload" label="Download" disabled={busy}
          onClick={() => run((t) => downloadPdf(report, runId, t))} />
      </span>
      {error && <span className="br-error-text">{error}</span>}
      <Modal id={`${id}-dialog`} size="lg" open={open} onClose={() => setOpen(false)} ariaLabelledBy={`${id}-dialog-header`}>
        <ModalHeader id={`${id}-dialog-header`} title={report.title} onCloseButtonClick={() => setOpen(false)} closeButtonAriaLabel="Close report" />
        <ModalBody id={`${id}-dialog-body`}>{markdown && <ReportBody markdown={markdown} />}</ModalBody>
      </Modal>
    </li>
  );
}
