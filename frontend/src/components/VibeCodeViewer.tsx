import { useState, useEffect } from 'react';
import { Copy, Check, Download, FileCode } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { ScrollArea } from '@/components/ui/scroll-area';
import { Badge } from '@/components/ui/badge';

interface VibeCodeViewerProps {
  sessionId: string | null;
  filePath: string | null;
}

function detectLanguage(path: string): string {
  const ext = path.split('.').pop()?.toLowerCase() ?? '';
  const map: Record<string, string> = {
    py: 'Python', ts: 'TypeScript', tsx: 'TypeScript', js: 'JavaScript',
    jsx: 'JavaScript', json: 'JSON', md: 'Markdown', html: 'HTML',
    css: 'CSS', yaml: 'YAML', yml: 'YAML', toml: 'TOML', sh: 'Shell',
    rs: 'Rust', go: 'Go', dart: 'Dart', cpp: 'C++', c: 'C',
  };
  return map[ext] ?? 'Text';
}

function syntaxHighlight(code: string, lang: string): string {
  // Minimal syntax highlighting via CSS classes applied to escaped HTML
  // For a production app you'd use highlight.js or prism — this is lightweight
  const escaped = code
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');

  if (lang === 'Python') {
    return escaped
      .replace(/(#[^\n]*)/g, '<span class="text-green-600 dark:text-green-400">$1</span>')
      .replace(/\b(def|class|import|from|return|if|else|elif|for|while|try|except|with|as|pass|raise|async|await|lambda|yield|not|and|or|in|is|True|False|None)\b/g,
        '<span class="text-purple-600 dark:text-purple-400 font-medium">$1</span>')
      .replace(/("""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|"[^"]*"|\'[^\']*\')/g,
        '<span class="text-amber-600 dark:text-amber-400">$1</span>');
  }
  if (lang === 'TypeScript' || lang === 'JavaScript') {
    return escaped
      .replace(/(\/\/[^\n]*)/g, '<span class="text-green-600 dark:text-green-400">$1</span>')
      .replace(/\b(const|let|var|function|return|if|else|for|while|class|import|export|from|async|await|interface|type|extends|implements|new|this|true|false|null|undefined)\b/g,
        '<span class="text-purple-600 dark:text-purple-400 font-medium">$1</span>')
      .replace(/("[^"]*"|'[^']*'|`[^`]*`)/g,
        '<span class="text-amber-600 dark:text-amber-400">$1</span>');
  }
  return escaped;
}

export function VibeCodeViewer({ sessionId, filePath }: VibeCodeViewerProps) {
  const [content, setContent] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!sessionId || !filePath) {
      setContent(null);
      setError(null);
      return;
    }
    setLoading(true);
    setError(null);
    fetch(`/api/sessions/${sessionId}/files/${filePath}`)
      .then((r) => r.json())
      .then((data) => {
        if (data.binary) {
          setContent('[Binary file — cannot display]');
        } else {
          setContent(data.content ?? '');
        }
      })
      .catch(() => setError('Could not load file'))
      .finally(() => setLoading(false));
  }, [sessionId, filePath]);

  const handleCopy = () => {
    if (content) {
      navigator.clipboard.writeText(content);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    }
  };

  const handleDownload = () => {
    if (!content || !filePath) return;
    const blob = new Blob([content], { type: 'text/plain' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filePath.split('/').pop() ?? 'file.txt';
    a.click();
    URL.revokeObjectURL(url);
  };

  const lang = filePath ? detectLanguage(filePath) : 'Text';
  const lines = content?.split('\n') ?? [];

  return (
    <div className="flex flex-col h-full bg-background">
      {/* Header */}
      <div className="h-14 flex items-center justify-between px-4 border-b border-border shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <FileCode className="w-4 h-4 text-muted-foreground shrink-0" />
          <span className="text-sm font-mono truncate text-muted-foreground">
            {filePath ?? 'No file selected'}
          </span>
          {filePath && <Badge variant="outline" className="text-xs shrink-0">{lang}</Badge>}
        </div>
        {content && (
          <div className="flex items-center gap-1 shrink-0">
            <Button variant="ghost" size="sm" onClick={handleCopy} className="h-7 px-2">
              {copied ? <Check className="w-3.5 h-3.5 text-green-500" /> : <Copy className="w-3.5 h-3.5" />}
            </Button>
            <Button variant="ghost" size="sm" onClick={handleDownload} className="h-7 px-2">
              <Download className="w-3.5 h-3.5" />
            </Button>
          </div>
        )}
      </div>

      {/* Content */}
      <ScrollArea className="flex-1">
        {loading && (
          <div className="flex items-center justify-center h-32 text-muted-foreground text-sm">
            Loading...
          </div>
        )}
        {error && (
          <div className="flex items-center justify-center h-32 text-destructive text-sm">
            {error}
          </div>
        )}
        {!loading && !error && !filePath && (
          <div className="flex flex-col items-center justify-center h-48 text-muted-foreground text-sm gap-2">
            <FileCode className="w-8 h-8 opacity-30" />
            <p>Click a file in the tree to view its contents</p>
          </div>
        )}
        {!loading && !error && content !== null && (
          <div className="font-mono text-xs leading-relaxed">
            <table className="w-full border-collapse">
              <tbody>
                {lines.map((line, i) => (
                  <tr key={i} className="hover:bg-muted/30">
                    <td className="select-none text-right pr-4 pl-3 py-0 text-muted-foreground/50 w-10 border-r border-border/30">
                      {i + 1}
                    </td>
                    <td
                      className="pl-4 pr-3 py-0 whitespace-pre"
                      dangerouslySetInnerHTML={{ __html: syntaxHighlight(line, lang) }}
                    />
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </ScrollArea>

      {content && (
        <div className="px-4 py-1.5 border-t border-border text-xs text-muted-foreground flex gap-4 shrink-0">
          <span>{lines.length} lines</span>
          <span>{content.length} chars</span>
          <span>{lang}</span>
        </div>
      )}
    </div>
  );
}
