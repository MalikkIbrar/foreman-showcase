import { useState, useEffect } from 'react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Terminal, Play, AlertCircle, Clock } from 'lucide-react';
import { Event } from '@/hooks/useSession';

interface RunOutputProps {
  events: Event[];
  brainState: string;
}

interface ProjectOutput {
  status: string;
  entry_point?: string;
  exit_code?: number;
  stdout?: string;
  stderr?: string;
  message?: string;
  error?: string;
}

export function RunOutput({ events, brainState }: RunOutputProps) {
  const [output, setOutput] = useState<ProjectOutput | null>(null);
  const [waitingForOutput, setWaitingForOutput] = useState(false);
  const [timeoutReached, setTimeoutReached] = useState(false);

  useEffect(() => {
    // Look for project_output event
    const outputEvent = events.find(e => e.type === 'project_output');
    if (outputEvent) {
      setOutput(outputEvent.data || outputEvent);
      setWaitingForOutput(false);
      setTimeoutReached(false);
    }
  }, [events]);

  useEffect(() => {
    // When Brain reaches COMPLETED, start waiting for output
    if (brainState === 'COMPLETED' && !output) {
      setWaitingForOutput(true);
      
      // Set timeout for 10 seconds
      const timeout = setTimeout(() => {
        if (!output) {
          setTimeoutReached(true);
          setWaitingForOutput(false);
        }
      }, 10000);

      return () => clearTimeout(timeout);
    }
  }, [brainState, output]);

  // Don't show anything until COMPLETED
  if (brainState !== 'COMPLETED' && brainState !== 'FAILED') {
    return null;
  }

  const renderOutput = () => {
    if (waitingForOutput) {
      return (
        <div className="flex items-center justify-center py-8 text-muted-foreground">
          <Clock className="w-5 h-5 mr-2 animate-pulse" />
          <span className="text-sm">Waiting for program output...</span>
        </div>
      );
    }

    if (timeoutReached && !output) {
      return (
        <div className="flex items-center justify-center py-8 text-muted-foreground">
          <AlertCircle className="w-5 h-5 mr-2" />
          <span className="text-sm">No runnable entry point found</span>
        </div>
      );
    }

    if (!output) {
      return (
        <div className="flex items-center justify-center py-8 text-muted-foreground">
          <Terminal className="w-5 h-5 mr-2" />
          <span className="text-sm">No output available</span>
        </div>
      );
    }

    // Handle different output statuses
    if (output.status === 'no_entry_point') {
      return (
        <div className="flex items-center justify-center py-8 text-muted-foreground">
          <AlertCircle className="w-5 h-5 mr-2" />
          <span className="text-sm">{output.message || 'No entry point found'}</span>
        </div>
      );
    }

    if (output.status === 'html_detected') {
      return (
        <div className="p-4 bg-blue-500/10 border border-blue-500/20 rounded-lg">
          <div className="flex items-start gap-3">
            <Play className="w-5 h-5 text-blue-500 mt-0.5" />
            <div>
              <p className="text-sm font-medium text-blue-500">HTML Entry Point Detected</p>
              <p className="text-xs text-muted-foreground mt-1">
                {output.message || `Open ${output.entry_point} in a browser to view.`}
              </p>
            </div>
          </div>
        </div>
      );
    }

    if (output.status === 'timeout') {
      return (
        <div className="space-y-3">
          <div className="flex items-center gap-2 text-yellow-500">
            <Clock className="w-4 h-4" />
            <span className="text-sm font-medium">Execution Timeout</span>
          </div>
          <div className="bg-black rounded-lg p-4 font-mono text-xs">
            <div className="text-yellow-400">
              {output.message || 'Program execution timed out after 10 seconds'}
            </div>
          </div>
        </div>
      );
    }

    if (output.status === 'error') {
      return (
        <div className="space-y-3">
          <div className="flex items-center gap-2 text-red-500">
            <AlertCircle className="w-4 h-4" />
            <span className="text-sm font-medium">Execution Error</span>
          </div>
          <div className="bg-black rounded-lg p-4 font-mono text-xs">
            <div className="text-red-400">{output.error || 'Unknown error'}</div>
          </div>
        </div>
      );
    }

    // Success case - show stdout/stderr
    return (
      <div className="space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Play className="w-4 h-4 text-green-500" />
            <span className="text-sm font-medium">
              {output.entry_point || 'Program Output'}
            </span>
          </div>
          {output.exit_code !== undefined && (
            <span className={`text-xs font-mono px-2 py-0.5 rounded ${
              output.exit_code === 0 
                ? 'bg-green-500/10 text-green-500' 
                : 'bg-red-500/10 text-red-500'
            }`}>
              exit {output.exit_code}
            </span>
          )}
        </div>
        
        <div className="bg-black rounded-lg p-4 font-mono text-xs space-y-2">
          {output.stdout && (
            <div className="text-green-400 whitespace-pre-wrap">
              {output.stdout}
            </div>
          )}
          {output.stderr && (
            <div className="text-red-400 whitespace-pre-wrap">
              {output.stderr}
            </div>
          )}
          {!output.stdout && !output.stderr && (
            <div className="text-muted-foreground italic">
              (no output)
            </div>
          )}
        </div>
      </div>
    );
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-sm font-semibold flex items-center gap-2">
          <Terminal className="w-4 h-4" />
          Run Output
        </CardTitle>
      </CardHeader>
      <CardContent>
        {renderOutput()}
      </CardContent>
    </Card>
  );
}
