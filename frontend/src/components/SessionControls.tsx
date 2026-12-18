import { Play, Pause, Check, MessageSquarePlus } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { useState } from 'react';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from '@/components/ui/dialog';
import { Textarea } from '@/components/ui/textarea';

interface SessionControlsProps {
  state: string;
  sessionId: string;
  activeWorkers?: number;
  costUsd?: number;
  onPause?: () => void;
  onResume?: () => void;
  onApprove?: () => void;
  onRequestChange?: (description: string) => void;
}

export function SessionControls({ 
  state, 
  sessionId, 
  activeWorkers = 0, 
  costUsd = 0,
  onPause, 
  onResume, 
  onApprove, 
  onRequestChange 
}: SessionControlsProps) {
  const [changeDialogOpen, setChangeDialogOpen] = useState(false);
  const [changeDescription, setChangeDescription] = useState('');

  const isPaused = state === 'PAUSED';
  const isAwaiting = state === 'AWAITING_APPROVAL';
  const isExecuting = state === 'EXECUTING' || state === 'CORRECTING';

  const handleRequestChange = () => {
    if (onRequestChange && changeDescription.trim()) {
      onRequestChange(changeDescription);
      setChangeDescription('');
      setChangeDialogOpen(false);
    }
  };

  return (
    <>
      <div className="rounded-lg border border-border bg-card p-4 space-y-3">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Session Controls</h3>
        <div className="flex flex-wrap gap-2">
          {isAwaiting && (
            <Button size="sm" onClick={onApprove} className="bg-success hover:bg-success/90 text-success-foreground gap-1.5">
              <Check className="w-3.5 h-3.5" />
              Approve
            </Button>
          )}
          {isExecuting && (
            <Button size="sm" variant="secondary" onClick={onPause} className="gap-1.5">
              <Pause className="w-3.5 h-3.5" />
              Pause
            </Button>
          )}
          {isPaused && (
            <Button size="sm" onClick={onResume} className="bg-primary hover:bg-primary/90 text-primary-foreground gap-1.5">
              <Play className="w-3.5 h-3.5" />
              Resume
            </Button>
          )}
          <Button size="sm" variant="outline" onClick={() => setChangeDialogOpen(true)} className="gap-1.5">
            <MessageSquarePlus className="w-3.5 h-3.5" />
            Request Change
          </Button>
        </div>
        <div className="grid grid-cols-3 gap-3 pt-2 border-t border-border">
          <div>
            <div className="text-[10px] uppercase tracking-wider text-muted-foreground">Session</div>
            <div className="text-xs font-mono text-foreground mt-0.5 truncate">{sessionId.slice(0, 8)}</div>
          </div>
          <div>
            <div className="text-[10px] uppercase tracking-wider text-muted-foreground">Workers</div>
            <div className="text-xs font-mono text-foreground mt-0.5">{activeWorkers} active</div>
          </div>
          <div>
            <div className="text-[10px] uppercase tracking-wider text-muted-foreground">Cost</div>
            <div className="text-xs font-mono text-primary mt-0.5">${costUsd.toFixed(2)}</div>
          </div>
        </div>
      </div>

      <Dialog open={changeDialogOpen} onOpenChange={setChangeDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Request Change</DialogTitle>
          </DialogHeader>
          <div className="space-y-4">
            <Textarea
              placeholder="Describe the change you want to make..."
              value={changeDescription}
              onChange={(e) => setChangeDescription(e.target.value)}
              rows={4}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setChangeDialogOpen(false)}>
              Cancel
            </Button>
            <Button onClick={handleRequestChange} disabled={!changeDescription.trim()}>
              Submit Change
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
