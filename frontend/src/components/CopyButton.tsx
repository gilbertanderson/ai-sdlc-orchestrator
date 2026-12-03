import { useEffect, useRef, useState } from "react";

/** Copies `text`, and says so for a moment. Falls back to a hidden textarea where the clipboard API is blocked. */
export function CopyButton({ text, label, className = "btn btn--ghost btn--small" }: { text: string; label: string; className?: string }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      document.execCommand("copy");
      area.remove();
    }
    setCopied(true);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setCopied(false), 1500);
  };

  return (
    <button type="button" className={className} onClick={copy}>
      {copied ? "Copied" : label}
      <span className="sr-only" role="status">
        {copied ? `${label}: copied to the clipboard` : ""}
      </span>
    </button>
  );
}

const quote = (v: string) => (/^[\w@%+=:,./-]+$/.test(v) ? v : `'${v.replace(/'/g, `'\\''`)}'`);

/** The terminal command that does what this run did. */
export function cliCommand(request: { repo?: string | null; base: string; head: string; demo?: boolean; scenario?: string }): string {
  if (request.demo) return `sdlc-orchestrator run --demo${request.scenario && request.scenario !== "invoicing" ? ` --scenario ${quote(request.scenario)}` : ""}`;
  return `sdlc-orchestrator run --repo ${quote(request.repo ?? ".")} --base ${quote(request.base)} --head ${quote(request.head)}`;
}
