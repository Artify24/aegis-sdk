"use client";

import React, { useState, useMemo } from "react";
import { Check, Copy, AlertTriangle, Info, Sparkles, ShieldAlert, Code2 } from "lucide-react";

interface MarkdownRendererProps {
  content: string;
  className?: string;
  autoFormatJson?: boolean;
}

// Simple syntax highlighter for code blocks
function highlightCode(code: string, language: string): React.ReactNode {
  const lang = language.toLowerCase();
  
  if (lang === "json") {
    // Basic JSON tokenization
    const tokens = code.split(/(\"[\s\S]*?\"|:\s*|-?\d+(?:\.\d+)?|true|false|null|[{}\[\],])/g);
    return tokens.map((token, i) => {
      if (!token) return null;
      if (token.startsWith('"') && token.endsWith('"')) {
        return <span key={i} className="text-emerald-300">{token}</span>;
      }
      if (/^-?\d+(?:\.\d+)?$/.test(token)) {
        return <span key={i} className="text-amber-300 font-semibold">{token}</span>;
      }
      if (/^(true|false|null)$/.test(token)) {
        return <span key={i} className="text-purple-400 font-bold">{token}</span>;
      }
      if (token === ": ") {
        return <span key={i} className="text-slate-400">: </span>;
      }
      return <span key={i} className="text-slate-200">{token}</span>;
    });
  }

  if (lang === "python" || lang === "py") {
    const pythonKeywords = new Set([
      "import", "from", "as", "def", "return", "class", "async", "await", "if", "elif", "else",
      "for", "while", "try", "except", "finally", "with", "yield", "lambda", "in", "is", "not",
      "and", "or", "pass", "break", "continue", "True", "False", "None"
    ]);

    const lines = code.split("\n");
    return lines.map((line, lineIdx) => {
      // Comments
      if (line.trim().startsWith("#")) {
        return <div key={lineIdx} className="text-slate-500 italic">{line}</div>;
      }

      const words = line.split(/(\s+|[(),.:\[\]{}"'=+\-*\/])/);
      return (
        <div key={lineIdx}>
          {words.map((w, wIdx) => {
            if (pythonKeywords.has(w)) {
              return <span key={wIdx} className="text-sky-400 font-semibold">{w}</span>;
            }
            if (w.startsWith('"') || w.startsWith("'")) {
              return <span key={wIdx} className="text-emerald-300">{w}</span>;
            }
            if (/^\d+$/.test(w)) {
              return <span key={wIdx} className="text-amber-300">{w}</span>;
            }
            return <span key={wIdx} className="text-slate-200">{w}</span>;
          })}
        </div>
      );
    });
  }

  // Fallback default
  return code;
}

export function CodeBlock({ code, language = "text" }: { code: string; language?: string }) {
  const [copied, setCopied] = useState(false);

  const copyToClipboard = () => {
    navigator.clipboard.writeText(code);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const cleanLang = language.trim().replace(/^lang-/, "");

  return (
    <div className="relative my-4 rounded-xl border border-slate-800 bg-[#0A0E17] overflow-hidden shadow-xl group">
      <div className="flex items-center justify-between px-4 py-2 bg-slate-900/80 border-b border-slate-800/80 text-xs text-slate-400 font-mono">
        <span className="uppercase tracking-wider text-sky-400 font-semibold flex items-center gap-1.5">
          <Code2 className="w-3.5 h-3.5" />
          {cleanLang || "CODE"}
        </span>
        <button
          onClick={copyToClipboard}
          className="flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-slate-800/80 hover:bg-slate-700 text-slate-300 hover:text-white transition-all text-xs font-sans border border-slate-700/50 cursor-pointer"
        >
          {copied ? (
            <>
              <Check className="w-3.5 h-3.5 text-emerald-400" />
              <span className="text-emerald-400 font-medium">Copied!</span>
            </>
          ) : (
            <>
              <Copy className="w-3.5 h-3.5" />
              <span>Copy</span>
            </>
          )}
        </button>
      </div>
      <pre className="p-4 overflow-x-auto text-xs sm:text-sm font-mono text-slate-200 leading-relaxed selection:bg-sky-500/30">
        <code>{highlightCode(code, cleanLang)}</code>
      </pre>
    </div>
  );
}

function renderInline(text: string): React.ReactNode {
  // Parses inline `code`, **bold**, *italic*, [link](url)
  const elements: React.ReactNode[] = [];
  let remaining = text;
  let key = 0;

  while (remaining.length > 0) {
    // Inline code: `code`
    const codeMatch = remaining.match(/^`([^`]+)`/);
    if (codeMatch) {
      elements.push(
        <code
          key={key++}
          className="px-1.5 py-0.5 rounded text-xs font-mono bg-slate-800/90 text-sky-300 border border-slate-700/60 mx-0.5"
        >
          {codeMatch[1]}
        </code>
      );
      remaining = remaining.slice(codeMatch[0].length);
      continue;
    }

    // Bold: **text** or __text__
    const boldMatch = remaining.match(/^(\*\*|__)(.*?)\1/);
    if (boldMatch) {
      elements.push(
        <strong key={key++} className="font-semibold text-white">
          {renderInline(boldMatch[2])}
        </strong>
      );
      remaining = remaining.slice(boldMatch[0].length);
      continue;
    }

    // Italic: *text* or _text_
    const italicMatch = remaining.match(/^(\*|_)(.*?)\1/);
    if (italicMatch) {
      elements.push(
        <em key={key++} className="italic text-slate-300">
          {renderInline(italicMatch[2])}
        </em>
      );
      remaining = remaining.slice(italicMatch[0].length);
      continue;
    }

    // Links: [text](url)
    const linkMatch = remaining.match(/^\[(.*?)\]\((.*?)\)/);
    if (linkMatch) {
      elements.push(
        <a
          key={key++}
          href={linkMatch[2]}
          target="_blank"
          rel="noopener noreferrer"
          className="text-sky-400 hover:text-sky-300 underline underline-offset-2 transition-colors inline-flex items-center gap-0.5"
        >
          {linkMatch[1]}
        </a>
      );
      remaining = remaining.slice(linkMatch[0].length);
      continue;
    }

    // Normal text chunk up to next special char
    const nextSpecial = remaining.search(/[`*_\[]/);
    if (nextSpecial === -1) {
      elements.push(remaining);
      break;
    } else if (nextSpecial === 0) {
      elements.push(remaining[0]);
      remaining = remaining.slice(1);
    } else {
      elements.push(remaining.slice(0, nextSpecial));
      remaining = remaining.slice(nextSpecial);
    }
  }

  return elements;
}

export function MarkdownRenderer({ content, className = "", autoFormatJson = true }: MarkdownRendererProps) {
  const rendered = useMemo(() => {
    if (!content) return null;

    // Check if entire content is JSON
    if (autoFormatJson) {
      const trimmed = content.trim();
      if ((trimmed.startsWith("{") && trimmed.endsWith("}")) || (trimmed.startsWith("[") && trimmed.endsWith("]"))) {
        let prettyJson: string | null = null;
        try {
          const parsed = JSON.parse(trimmed);
          prettyJson = JSON.stringify(parsed, null, 2);
        } catch {
          // not valid JSON, proceed to standard markdown parsing
        }
        if (prettyJson !== null) {
          return <CodeBlock code={prettyJson} language="json" />;
        }
      }
    }

    // Split markdown into blocks
    const lines = content.split("\n");
    const blocks: React.ReactNode[] = [];
    let i = 0;
    let blockKey = 0;

    while (i < lines.length) {
      const line = lines[i];

      // Fenced code block ```lang
      if (line.trim().startsWith("```")) {
        const lang = line.trim().slice(3).trim();
        const codeLines: string[] = [];
        i++;
        while (i < lines.length && !lines[i].trim().startsWith("```")) {
          codeLines.push(lines[i]);
          i++;
        }
        i++; // skip closing ```
        blocks.push(
          <CodeBlock
            key={blockKey++}
            code={codeLines.join("\n")}
            language={lang || "text"}
          />
        );
        continue;
      }

      // Empty line
      if (line.trim() === "") {
        i++;
        continue;
      }

      // Headings
      if (line.startsWith("# ")) {
        blocks.push(
          <h1 key={blockKey++} className="text-2xl sm:text-3xl font-display font-bold text-white mt-6 mb-3 pb-2 border-b border-slate-800">
            {renderInline(line.slice(2))}
          </h1>
        );
        i++;
        continue;
      }
      if (line.startsWith("## ")) {
        blocks.push(
          <h2 key={blockKey++} className="text-xl sm:text-2xl font-display font-semibold text-white mt-5 mb-2.5">
            {renderInline(line.slice(3))}
          </h2>
        );
        i++;
        continue;
      }
      if (line.startsWith("### ")) {
        blocks.push(
          <h3 key={blockKey++} className="text-lg font-semibold text-sky-300 mt-4 mb-2">
            {renderInline(line.slice(4))}
          </h3>
        );
        i++;
        continue;
      }
      if (line.startsWith("#### ")) {
        blocks.push(
          <h4 key={blockKey++} className="text-base font-semibold text-slate-200 mt-3 mb-1.5">
            {renderInline(line.slice(5))}
          </h4>
        );
        i++;
        continue;
      }

      // Blockquotes & Callouts
      if (line.startsWith(">")) {
        const quoteLines: string[] = [];
        while (i < lines.length && lines[i].startsWith(">")) {
          quoteLines.push(lines[i].replace(/^>\s?/, ""));
          i++;
        }
        const fullQuote = quoteLines.join("\n");

        if (fullQuote.startsWith("[!NOTE]")) {
          blocks.push(
            <div key={blockKey++} className="my-4 p-4 rounded-xl border border-sky-500/30 bg-sky-950/20 text-sky-200 flex items-start gap-3">
              <Info className="w-5 h-5 text-sky-400 shrink-0 mt-0.5" />
              <div className="text-sm leading-relaxed">{renderInline(fullQuote.replace("[!NOTE]", "").trim())}</div>
            </div>
          );
        } else if (fullQuote.startsWith("[!WARNING]")) {
          blocks.push(
            <div key={blockKey++} className="my-4 p-4 rounded-xl border border-amber-500/30 bg-amber-950/20 text-amber-200 flex items-start gap-3">
              <AlertTriangle className="w-5 h-5 text-amber-400 shrink-0 mt-0.5" />
              <div className="text-sm leading-relaxed">{renderInline(fullQuote.replace("[!WARNING]", "").trim())}</div>
            </div>
          );
        } else if (fullQuote.startsWith("[!TIP]")) {
          blocks.push(
            <div key={blockKey++} className="my-4 p-4 rounded-xl border border-emerald-500/30 bg-emerald-950/20 text-emerald-200 flex items-start gap-3">
              <Sparkles className="w-5 h-5 text-emerald-400 shrink-0 mt-0.5" />
              <div className="text-sm leading-relaxed">{renderInline(fullQuote.replace("[!TIP]", "").trim())}</div>
            </div>
          );
        } else {
          blocks.push(
            <blockquote key={blockKey++} className="my-4 pl-4 border-l-2 border-sky-500/60 italic text-slate-300 text-sm leading-relaxed bg-slate-900/30 py-2 rounded-r-lg">
              {renderInline(fullQuote)}
            </blockquote>
          );
        }
        continue;
      }

      // Table detection: line contains |
      if (line.trim().startsWith("|") && line.trim().endsWith("|")) {
        const tableLines: string[] = [];
        while (i < lines.length && lines[i].trim().startsWith("|") && lines[i].trim().endsWith("|")) {
          tableLines.push(lines[i].trim());
          i++;
        }

        if (tableLines.length >= 2) {
          const headerRow = tableLines[0].split("|").slice(1, -1).map(c => c.trim());
          const rows = tableLines.slice(2).map(r => r.split("|").slice(1, -1).map(c => c.trim()));

          blocks.push(
            <div key={blockKey++} className="my-4 overflow-x-auto rounded-xl border border-slate-800 bg-[#0A0E17]/60 shadow-lg">
              <table className="w-full text-left text-xs sm:text-sm border-collapse">
                <thead>
                  <tr className="border-b border-slate-800 bg-slate-900/80 text-xs font-semibold text-slate-400 uppercase tracking-wider">
                    {headerRow.map((cell, cIdx) => (
                      <th key={cIdx} className="py-3 px-4 font-semibold">{renderInline(cell)}</th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60 text-slate-300">
                  {rows.map((row, rIdx) => (
                    <tr key={rIdx} className="hover:bg-slate-900/40 transition-colors">
                      {row.map((cell, cIdx) => (
                        <td key={cIdx} className="py-2.5 px-4">{renderInline(cell)}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
          continue;
        }
      }

      // Lists: Unordered (- or *)
      if (/^\s*[-*]\s+/.test(line)) {
        const listItems: string[] = [];
        while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
          listItems.push(lines[i].replace(/^\s*[-*]\s+/, ""));
          i++;
        }
        blocks.push(
          <ul key={blockKey++} className="my-3 space-y-1.5 pl-2">
            {listItems.map((item, itemIdx) => (
              <li key={itemIdx} className="flex items-start gap-2.5 text-sm text-slate-300 leading-relaxed">
                <span className="w-1.5 h-1.5 rounded-full bg-sky-400 mt-2 shrink-0" />
                <span>{renderInline(item)}</span>
              </li>
            ))}
          </ul>
        );
        continue;
      }

      // Lists: Ordered (1. 2.)
      if (/^\s*\d+\.\s+/.test(line)) {
        const listItems: string[] = [];
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          listItems.push(lines[i].replace(/^\s*\d+\.\s+/, ""));
          i++;
        }
        blocks.push(
          <ol key={blockKey++} className="my-3 space-y-2 pl-2">
            {listItems.map((item, itemIdx) => (
              <li key={itemIdx} className="flex items-start gap-3 text-sm text-slate-300 leading-relaxed">
                <span className="w-5 h-5 rounded-md bg-slate-800 border border-slate-700 text-sky-400 text-xs font-mono font-semibold flex items-center justify-center shrink-0">
                  {itemIdx + 1}
                </span>
                <span>{renderInline(item)}</span>
              </li>
            ))}
          </ol>
        );
        continue;
      }

      // Horizontal rule: --- or ***
      if (/^(---|\*\*\*|___)\s*$/.test(line.trim())) {
        blocks.push(<hr key={blockKey++} className="my-6 border-slate-800" />);
        i++;
        continue;
      }

      // Regular paragraph
      const paragraphLines: string[] = [];
      while (
        i < lines.length &&
        lines[i].trim() !== "" &&
        !lines[i].startsWith("#") &&
        !lines[i].startsWith(">") &&
        !lines[i].trim().startsWith("```") &&
        !lines[i].trim().startsWith("|") &&
        !/^\s*[-*]\s+/.test(lines[i]) &&
        !/^\s*\d+\.\s+/.test(lines[i])
      ) {
        paragraphLines.push(lines[i]);
        i++;
      }

      if (paragraphLines.length > 0) {
        blocks.push(
          <p key={blockKey++} className="text-sm sm:text-base text-slate-300 leading-relaxed my-2.5">
            {renderInline(paragraphLines.join(" "))}
          </p>
        );
      }
    }

    return blocks;
  }, [content, autoFormatJson]);

  return <div className={`prose-slate max-w-none space-y-1 ${className}`}>{rendered}</div>;
}
