import { CheckCircle2, AlertTriangle, XCircle } from 'lucide-react';
import type { ProviderConfig } from '@/lib/mock-data';

const statusIcons: Record<string, React.ReactNode> = {
  healthy: <CheckCircle2 className="w-3.5 h-3.5 text-success" />,
  degraded: <AlertTriangle className="w-3.5 h-3.5 text-warning" />,
  down: <XCircle className="w-3.5 h-3.5 text-destructive" />,
};

const roleLabels: Record<string, string> = {
  claude_sonnet: 'Brain',
  deepseek_v3: 'Workers',
  gpt4o: 'Fallback',
  local_qwen: 'Local',
};

interface ProviderPanelProps {
  providers: ProviderConfig[];
}

export function ProviderPanel({ providers }: ProviderPanelProps) {
  return (
    <div className="rounded-lg border border-border bg-card overflow-hidden">
      <div className="px-4 py-3 border-b border-border">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Providers</h3>
      </div>
      <div className="divide-y divide-border">
        {providers.map(p => (
          <div key={p.name} className="px-4 py-3 flex items-center justify-between">
            <div className="flex items-center gap-2.5">
              {statusIcons[p.status]}
              <div>
                <div className="text-sm font-medium text-foreground">{p.model}</div>
                <div className="text-[10px] text-muted-foreground">
                  {roleLabels[p.name] || p.type} · ${p.cost_per_1k_input}/{p.cost_per_1k_output} per 1k tok
                </div>
              </div>
            </div>
            <span className={`text-[10px] font-mono px-2 py-0.5 rounded-full ${
              p.status === 'healthy' ? 'bg-success/10 text-success' :
              p.status === 'degraded' ? 'bg-warning/10 text-warning' :
              'bg-destructive/10 text-destructive'
            }`}>
              {p.status}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
