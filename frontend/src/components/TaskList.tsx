import { motion } from 'framer-motion';
import { CheckCircle2, Circle, Loader2, AlertCircle, RefreshCw, ChevronRight, Lock } from 'lucide-react';

type TaskStatus = 'completed' | 'in_progress' | 'pending' | 'failed' | 'correcting';

const statusConfig: Record<TaskStatus, { icon: React.ReactNode; color: string; bg: string }> = {
  completed: { icon: <CheckCircle2 className="w-4 h-4" />, color: 'text-success', bg: 'bg-success/10' },
  in_progress: { icon: <Loader2 className="w-4 h-4 animate-spin" />, color: 'text-primary', bg: 'bg-primary/10' },
  pending: { icon: <Circle className="w-4 h-4" />, color: 'text-muted-foreground', bg: 'bg-muted' },
  failed: { icon: <AlertCircle className="w-4 h-4" />, color: 'text-destructive', bg: 'bg-destructive/10' },
  correcting: { icon: <RefreshCw className="w-4 h-4 animate-spin" />, color: 'text-warning', bg: 'bg-warning/10' },
};

interface Task {
  id: string;
  title: string;
  status: string;
  depends_on: string[];
  files_owned: string[];
  max_corrections?: number;
  correction_attempts?: number;
  assigned_to?: string;
}

interface TaskListProps {
  tasks: Task[];
}

export function TaskList({ tasks }: TaskListProps) {
  return (
    <div className="rounded-lg border border-border bg-card overflow-hidden">
      <div className="px-4 py-3 border-b border-border">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Task Graph</h3>
      </div>
      <div className="divide-y divide-border max-h-[500px] overflow-y-auto scrollbar-thin">
        {tasks.length === 0 ? (
          <div className="px-4 py-8 text-center text-sm text-muted-foreground">
            No tasks yet
          </div>
        ) : (
          tasks.map((task, i) => {
            const status = (task.status as TaskStatus) || 'pending';
            const config = statusConfig[status] || statusConfig.pending;
            return (
              <motion.div
                key={task.id}
                initial={{ opacity: 0, x: -8 }}
                animate={{ opacity: 1, x: 0 }}
                transition={{ delay: i * 0.03 }}
                className="px-4 py-3 hover:bg-secondary/50 transition-colors group"
              >
                <div className="flex items-start gap-3">
                  <div className={`mt-0.5 ${config.color}`}>
                    {config.icon}
                  </div>
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-medium text-foreground truncate">{task.title}</span>
                      {(task.correction_attempts || 0) > 0 && (
                        <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-warning/15 text-warning">
                          {task.correction_attempts}/{task.max_corrections || 3}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-2 mt-1">
                      <span className="text-xs font-mono text-muted-foreground">{task.id}</span>
                      {task.assigned_to && (
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-worker/10 text-worker font-medium">
                          {task.assigned_to}
                        </span>
                      )}
                      {task.depends_on.length > 0 && (
                        <span className="text-[10px] text-muted-foreground flex items-center gap-0.5">
                          <Lock className="w-2.5 h-2.5" />
                          {task.depends_on.length} dep{task.depends_on.length > 1 ? 's' : ''}
                        </span>
                      )}
                    </div>
                    {task.files_owned.length > 0 && (
                      <div className="mt-1.5 flex flex-wrap gap-1">
                        {task.files_owned.slice(0, 2).map(f => (
                          <span key={f} className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-muted text-muted-foreground">
                            {f.split('/').pop()}
                          </span>
                        ))}
                        {task.files_owned.length > 2 && (
                          <span className="text-[10px] text-muted-foreground">+{task.files_owned.length - 2}</span>
                        )}
                      </div>
                    )}
                  </div>
                  <ChevronRight className="w-4 h-4 text-muted-foreground opacity-0 group-hover:opacity-100 transition-opacity mt-0.5" />
                </div>
              </motion.div>
            );
          })
        )}
      </div>
    </div>
  );
}
