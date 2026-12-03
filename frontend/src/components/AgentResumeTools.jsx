import { useEffect, useId, useRef, useState } from "react";
import API from "../services/api";

const ROOT = "/api/agent/resume-tools";
const MAX_PDF_BYTES = 5 * 1024 * 1024;
const openingKey = (opening) => JSON.stringify([opening.url, opening.title]);
const safeError = (error, fallback) => typeof error?.response?.data?.detail === "string"
  ? error.response.data.detail : fallback;

export default function AgentResumeTools({
  campaignId, openings = [], activeResumeKey = "", activeResumeVersion = null, onActiveResumeChanged, workspaceBusy = false,
}) {
  const titleId = useId();
  const [variants, setVariants] = useState([]);
  const [limit, setLimit] = useState(null);
  const [version, setVersion] = useState("");
  const [option, setOption] = useState("");
  const [ats, setAts] = useState(null);
  const [guide, setGuide] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [deleteSelection, setDeleteSelection] = useState(null);
  const [activateSelection, setActivateSelection] = useState(null);
  const activationIsStale = !!activateSelection && activateSelection.expectedVersion !== activeResumeVersion;
  const lock = useRef(false);
  const jobs = [...new Map(openings.filter((item) => item?.url && item?.title)
    .map((item) => [openingKey(item), item])).values()].slice(0, 100);
  const chosen = jobs.find((item) => openingKey(item) === option);
  const reviewKey = version || `active:${activeResumeKey}`;
  const showGuide = !!chosen && guide?.campaign === campaignId && guide?.opening === option && guide?.reviewKey === reviewKey;
  const showAts = ats?.reviewKey === reviewKey;

  useEffect(() => {
    const controller = new AbortController();
    API.get(`${ROOT}/variants`, { signal: controller.signal, skipRetry: true }).then(({ data }) => {
      if (controller.signal.aborted) return;
      setVariants(data.variants || []);
      setLimit(data.limit);
    }).catch((issue) => {
      if (!controller.signal.aborted) setError(safeError(issue, "Could not load the résumé variant library."));
    });
    return () => controller.abort();
  }, []);

  async function action(label, perform) {
    if (lock.current) return;
    lock.current = true;
    setBusy(label);
    setStatus("");
    setError("");
    try {
      await perform();
    } catch (issue) {
      setError(safeError(issue, "Could not complete this action. Try again."));
    } finally {
      lock.current = false;
      setBusy("");
    }
  }

  function retryLibrary() {
    action("Checking the variant library…", async () => {
      const { data } = await API.get(`${ROOT}/variants`, { skipRetry: true });
      setVariants(data.variants || []);
      setLimit(data.limit);
    });
  }

  function upload(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    const file = values.get("file");
    if (!file?.size || !/\.pdf$/i.test(file.name)) return setError("Choose a PDF file to save as a variant.");
    if (file.size > MAX_PDF_BYTES) return setError("The maximum PDF size is 5 MB.");
    action("Saving variant…", async () => {
      const { data } = await API.post(`${ROOT}/variants`, values, { skipRetry: true });
      setVariants((previous) => [data, ...previous.filter((item) => item.version !== data.version)]);
      setVersion(data.version);
      setStatus("Variant saved. Your active application résumé was not changed.");
      form.reset();
    });
  }

  function download(item) {
    action("Preparing PDF download…", async () => {
      const { data } = await API.get(`${ROOT}/variants/${item.version}/file`,
        { responseType: "blob", skipRetry: true });
      const url = URL.createObjectURL(data);
      const link = document.createElement("a");
      link.href = url;
      link.download = item.fileName || "resume.pdf";
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      setStatus("PDF downloaded. Your active application résumé was not changed.");
    });
  }

  function activate() {
    if (!activateSelection || activationIsStale || !onActiveResumeChanged || workspaceBusy) return;
    action("Replacing active application résumé…", async () => {
      const { item, expectedVersion } = activateSelection;
      const { data } = await API.post(`${ROOT}/variants/${item.version}/activate`, {
        expectedActiveVersion: expectedVersion, confirmed: true,
      }, { skipRetry: true });
      onActiveResumeChanged(data);
      setActivateSelection(null);
      setVersion("");
      setAts(null);
      setGuide(null);
      setStatus("Active résumé replaced. Review new drafts before sending. Nothing was sent by this action.");
    });
  }

  function remove(item) {
    action("Deleting variant…", async () => {
      await API.delete(`${ROOT}/variants/${item.version}`, { skipRetry: true });
      setVariants((previous) => previous.filter((entry) => entry.version !== item.version));
      if (version === item.version) setVersion("");
      setDeleteSelection(null);
      setStatus("Variant deleted. Your active application résumé was not changed.");
    });
  }

  function inspectAts() {
    action("Reading extracted résumé text…", async () => {
      setAts(null);
      const { data } = await API.get(`${ROOT}/ats`, { params: version ? { version } : {}, skipRetry: true });
      setAts({ reviewKey, data });
    });
  }

  function prepareGuide() {
    if (!campaignId || !chosen) return;
    action("Comparing résumé with the saved opening…", async () => {
      setGuide(null);
      const { data } = await API.post(`${ROOT}/campaigns/${encodeURIComponent(campaignId)}/role-guide`,
        { listingUrl: chosen.url, listingTitle: chosen.title, version: version || null }, { skipRetry: true });
      setGuide({ campaign: campaignId, opening: option, reviewKey, data });
    });
  }

  function copyDraft(draft) {
    action("Copying draft…", async () => {
      await navigator.clipboard.writeText(`Subject: ${draft.subject}\n\n${draft.body}`);
      setStatus("Draft copied. Nothing was sent.");
    });
  }

  return (
    <section aria-labelledby={titleId} className="rounded-2xl border border-[var(--border)] p-4 space-y-4">
      <h2 id={titleId} className="text-lg font-semibold">Résumé tools and interview prep</h2>
      <p className="text-sm">
        Saved PDFs stay separate from your active application résumé. One active file is used for the
        entire email batch, not a different file for each application.
      </p>
      {error && <p className="text-sm break-words" role="alert">{error}</p>}
      {(busy || status) && <p className="text-sm" role="status">{busy || status}</p>}
      <details className="space-y-3">
        <summary className="cursor-pointer font-medium">Manage saved PDF variants{limit && ` (${variants.length}/${limit})`}</summary>
        {limit == null && error && (
          <button type="button" className="btn-ghost" disabled={!!busy} onClick={retryLibrary}>Retry loading saved variants</button>
        )}
        {variants.map((item) => (
          <div key={item.version} className="flex flex-wrap items-center gap-2 text-sm">
            <p className="break-all"><strong>{item.label}</strong> · {item.fileName}</p>
            <button type="button" className="btn-ghost" disabled={!!busy} onClick={() => download(item)}>Download PDF</button>
            {onActiveResumeChanged && (
              <button type="button" className="btn-ghost" disabled={!!busy || workspaceBusy}
                onClick={() => {
                  setDeleteSelection(null);
                  setActivateSelection({ item, expectedVersion: activeResumeVersion });
                }}>Use as active résumé</button>
            )}
            <button type="button" className="btn-ghost" disabled={!!busy} onClick={() => {
              setActivateSelection(null);
              setDeleteSelection(item);
            }}>Delete variant</button>
          </div>
        ))}
        {activateSelection && (
          <div className="rounded border border-[var(--border)] p-2 space-y-2" role="group" aria-label="Confirm active résumé replacement">
            <p className="text-sm break-words">Make “{activateSelection.item.fileName}” your active application résumé?</p>
            <p className="text-sm">
              This replaces your current active file and invalidates drafts and previews that used it.
              Unsent approvals tied to the old file are stopped. Already-sent or in-flight email cannot be recalled.
              The selected variant stays in your library. Keep a copy of your current file if you still need it.
            </p>
            {activationIsStale && <p className="text-sm" role="alert">The active résumé changed. Close this confirmation and select a variant again.</p>}
            <button type="button" className="btn-primary" disabled={!!busy || workspaceBusy || activationIsStale}
              onClick={activate}>Replace active résumé</button>
            <button type="button" className="btn-ghost" disabled={!!busy}
              onClick={() => setActivateSelection(null)}>Keep current résumé</button>
          </div>
        )}
        {deleteSelection && (
          <div className="rounded border border-[var(--border)] p-2 space-y-2">
            <p className="text-sm break-words">Delete the saved variant “{deleteSelection.label}”? The active application résumé is unaffected.</p>
            <button type="button" className="btn-ghost" disabled={!!busy}
              onClick={() => remove(deleteSelection)}>Confirm variant deletion</button>
            <button type="button" className="btn-ghost" disabled={!!busy}
              onClick={() => setDeleteSelection(null)}>Keep variant</button>
          </div>
        )}
        {limit != null && variants.length < limit && (
          <form onSubmit={upload} className="flex flex-wrap gap-2 items-end">
            <label className="block text-sm">Variant label
              <input required name="label" maxLength={80} placeholder="e.g. Backend applications"
                className="block rounded border border-[var(--border)] bg-transparent p-2" />
            </label>
            <label className="block text-sm">PDF (max 5 MB)
              <input required name="file" type="file" accept=".pdf,application/pdf" className="block w-full max-w-xs" />
            </label>
            <button className="btn-primary" disabled={!!busy}>Save separate PDF</button>
          </form>
        )}
      </details>

      <label className="block text-sm">
        Résumé to inspect
        <select className="block w-full rounded border border-[var(--border)] bg-[var(--bg)] p-2"
          value={version} onChange={(event) => setVersion(event.target.value)} disabled={!!busy}>
          <option value="">Active application résumé</option>
          {variants.map((item) => <option value={item.version} key={item.version}>{item.label} · {item.fileName}</option>)}
        </select>
      </label>
      <button type="button" className="btn-ghost" disabled={!!busy} onClick={inspectAts}>Check ATS text extraction</button>
      {showAts && (
        <section aria-label="ATS text review results" className="space-y-2 text-sm">
          <p><strong>Extracted text from {ats.data.fileName}</strong></p>
          <p>{ats.data.limitations}</p>
          <ul className="list-disc pl-5">
            {ats.data.warnings.map((warning) => <li key={warning}>{warning}</li>)}
            <li>{ats.data.linkCount} URL(s) detected. They were not opened.</li>
          </ul>
          <details>
            <summary className="cursor-pointer font-medium">Show extracted résumé text</summary>
            <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words border border-[var(--border)] rounded p-3">{ats.data.textPreview}</pre>
            {ats.data.previewTruncated && <p>Preview truncated at 20,000 characters.</p>}
          </details>
        </section>
      )}

      <section aria-label="Role preparation" className="space-y-2">
        <h3 className="font-semibold">Tailor for a saved opening</h3>
        {campaignId && jobs.length > 0 ? (
          <>
            <label className="block text-sm">Opening
              <select className="block w-full rounded border border-[var(--border)] bg-[var(--bg)] p-2"
                value={chosen ? option : ""} disabled={!!busy} onChange={(event) => setOption(event.target.value)}>
                <option value="">Choose an opening</option>
                {jobs.map((item) => <option key={openingKey(item)} value={openingKey(item)}>{item.name} · {item.title}</option>)}
              </select>
            </label>
            <button type="button" className="btn-primary" disabled={!chosen || !!busy} onClick={prepareGuide}>
              Prepare résumé guidance, draft and interview brief
            </button>
          </>
        ) : <p className="text-sm">Select a campaign and run discovery to prepare for a saved opening.</p>}
        {showGuide && (
          <div className="space-y-2 text-sm">
            <p><strong>{guide.data.role} · {guide.data.company}</strong> · {guide.data.resumeFileName}</p>
            <p>{guide.data.limitations}</p>
            <h4 className="font-medium">Résumé tailoring</h4>
            <ul className="list-disc pl-5">{guide.data.tailoring.map((line) => <li key={line}>{line}</li>)}</ul>
            {guide.data.evidence.filter((item) => item.lines.length > 0).map((item) => (
              <p key={item.skill}><strong>{item.skill}:</strong> {item.lines[0]}</p>
            ))}
            {guide.data.requirementsToCheck.length > 0 && (
              <p>Published skills not found in this file: {guide.data.requirementsToCheck.join(", ")}. Check the employer’s requirements before applying.</p>
            )}
            <h4 className="font-medium">Study questions</h4>
            <ol className="list-decimal pl-5">{guide.data.questions.map((line) => <li key={line}>{line}</li>)}</ol>
            <details className="space-y-2">
              <summary className="cursor-pointer font-medium">Review evidence-backed draft</summary>
              <p>Confirm the actual attachment and recipient before using this draft.</p>
              <p>Subject: {guide.data.draft.subject}</p>
              <pre className="whitespace-pre-wrap break-words font-sans">{guide.data.draft.body}</pre>
              <button type="button" className="btn-ghost" disabled={!!busy} onClick={() => copyDraft(guide.data.draft)}>Copy draft</button>
            </details>
          </div>
        )}
      </section>
    </section>
  );
}
