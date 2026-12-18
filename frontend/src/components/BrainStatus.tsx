import { motion } from 'framer-motion';
import { Brain, Pause, Play, CheckCircle, AlertTriangle, Clock, RefreshCw, MessageSquare } from 'lucide-react';

type BrainState = 'IDLE' | 'PLANNING' | 'AWAITING_APPROVAL' | 'EXECUTING' | 'PAUSED' | 'CORRECTING' | 'CHANGE_REQUESTED' | 'RE_PLANNING' | 'COMPLETED' | 'FAILED';

const stateConfig: Record<BrainState, { label: string; color: string; icon: React.ReactNode; pulse: boolean }> = {
  IDLE: { label: 'Idle', color: 'text-muted-foreground', icon: <Clock className="w-4 h-4" />, pulse: false },
  PLANNING: { label: 'Planning', color: 'text-brain', icon: <Brain className="w-4 h-4" />, pulse: true },
  AWAITING_APPROVAL: { label: 'Awaiting Approval', color: 'text-warning', icon: <AlertTriangle className="w-4 h-4" />, pulse: true },
  EXECUTING: { label: 'Executing', color: 'text-primary', icon: <Play className="w-4 h-4" />, pulse: true },
  PAUSED: { label: 'Paused', color: 'text-warning', icon: <Pause className="w-4 h-4" />, pulse: false },
  CORRECTING: { label: 'Correcting', color: 'text-warning', icon: <RefreshCw className="w-4 h-4" />, pulse: true },
  CHANGE_REQUESTED: { label: 'Change Requested', color: 'text-warning', icon: <MessageSquare className="w-4 h-4" />, pulse: true },
  RE_PLANNING: { label: 'Re-Planning', color: 'text-brain', icon: <Brain className="w-4 h-4" />, pulse: true },
  COMPLETED: { label: 'Completed', color: 'text-success', icon: <CheckCircle className="w-4 h-4" />, pulse: false },
  FAILED: { label: 'Failed', color: 'text-destructive', icon: <AlertTriangle className="w-4 h-4" />, pulse: false },
};

interface Task {
  id: string;
  status: string;
}

interface BrainStatusProps {
  state: string;
  tasks: Task[];
  activeWorkers?: number;
  costUsd?: number;
}

export function BrainStatus({ state, tasks, activeWorkers = 0, costUsd = 0 }: BrainStatusProps) {
  const brainState = (state as BrainState) || 'IDLE';
  const config = stateConfig[brainState] || stateConfig.IDLE;
  
  const completedTasks = tasks.filter(t => t.status === 'completed').length;
  const totalTasks = tasks.length;
  const progress = totalTasks > 0 ? (completedTasks / totalTasks) * 100 : 0;

  return (
    <div className="rounded-lg border border-border bg-card p-4 space-y-4">
      <div className="flex items-center justify-between">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Brain Status</h3>
        <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <span>State:</span>
          <span className="text-foreground font-medium capitalize">{brainState.toLowerCase().replace('_', ' ')}</span>
        </div>
      </div>

      <div className="flex items-center gap-3">
        <motion.div
          className={`relative flex items-center justify-center w-10 h-10 rounded-lg bg-secondary ${config.color}`}
          animate={config.pulse ? { scale: [1, 1.05, 1] } : {}}
          transition={{ duration: 2, repeat: Infinity }}
        >
          {config.icon}
          {config.pulse && (
            <span className="absolute inset-0 rounded-lg animate-pulse-glow bg-current opacity-20" />
          )}
        </motion.div>
        <div>
          <div className={`text-sm font-semibold ${config.color}`}>{config.label}</div>
          <div className="text-xs text-muted-foreground">
            {activeWorkers} workers active
          </div>
        </div>
      </div>

      <div className="space-y-1.5">
        <div className="flex justify-between text-xs text-muted-foreground">
          <span>Progress</span>
          <span className="text-foreground font-mono">{completedTasks}/{totalTasks} tasks</span>
        </div>
        <div className="h-2 rounded-full bg-secondary overflow-hidden">
          <motion.div
            className="h-full rounded-full bg-primary"
            initial={{ width: 0 }}
            animate={{ width: `${progress}%` }}
            transition={{ duration: 0.8, ease: 'easeOut' }}
          />
        </div>
      </div>

      <div className="flex items-center justify-between pt-1 border-t border-border">
        <div className="flex items-center gap-1 text-xs text-muted-foreground">
          <CheckCircle className="w-3 h-3 text-success" />
          <span>{completedTasks} done</span>
        </div>
        <div className="text-xs font-mono text-primary">
          ${costUsd.toFixed(2)}
        </div>
      </div>
    </div>
  );
}
