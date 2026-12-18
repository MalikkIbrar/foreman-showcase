import { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { Sidebar } from '@/components/Sidebar';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { Loader2, Play } from 'lucide-react';

interface Session {
  session_id: string;
  project_id: string;
  description: string;
  state: string;
  created_at: number;
}

const stateColors: Record<string, string> = {
  IDLE: 'bg-gray-500',
  PLANNING: 'bg-blue-500',
  AWAITING_APPROVAL: 'bg-yellow-500',
  EXECUTING: 'bg-green-500',
  PAUSED: 'bg-orange-500',
  COMPLETED: 'bg-emerald-500',
  FAILED: 'bg-red-500',
};

const Projects = () => {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const navigate = useNavigate();

  useEffect(() => {
    fetchSessions();
  }, []);

  const fetchSessions = async () => {
    try {
      setLoading(true);
      const response = await fetch('http://localhost:8000/api/sessions');
      
      if (!response.ok) {
        throw new Error('Failed to fetch sessions');
      }
      
      const data = await response.json();
      setSessions(data.sessions || []);
      setError(null);
    } catch (err) {
      console.error('Failed to fetch sessions:', err);
      setError('Failed to load projects');
    } finally {
      setLoading(false);
    }
  };

  const handleResume = (sessionId: string) => {
    navigate(`/?session=${sessionId}`);
  };

  const formatDate = (timestamp: number) => {
    const date = new Date(timestamp * 1000);
    return date.toLocaleString('en-US', {
      month: 'short',
      day: 'numeric',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  };

  return (
    <div className="flex h-screen bg-background overflow-hidden">
      <Sidebar />
      <div className="flex-1 flex flex-col min-w-0">
        <header className="h-14 border-b border-border flex items-center justify-between px-6 shrink-0">
          <div>
            <h1 className="text-sm font-semibold text-foreground">Projects</h1>
            <p className="text-[10px] text-muted-foreground font-mono">
              All sessions
            </p>
          </div>
          <Button size="sm" onClick={() => navigate('/')}>
            New Project
          </Button>
        </header>
        <main className="flex-1 overflow-y-auto p-6 scrollbar-thin">
          {loading ? (
            <div className="flex items-center justify-center h-full">
              <Loader2 className="w-8 h-8 animate-spin text-muted-foreground" />
            </div>
          ) : error ? (
            <div className="flex items-center justify-center h-full">
              <div className="text-center space-y-4">
                <p className="text-destructive">{error}</p>
                <Button onClick={fetchSessions}>Retry</Button>
              </div>
            </div>
          ) : sessions.length === 0 ? (
            <div className="flex items-center justify-center h-full">
              <div className="text-center space-y-4">
                <h2 className="text-2xl font-bold">No Projects Yet</h2>
                <p className="text-muted-foreground">Create your first project to get started</p>
                <Button onClick={() => navigate('/')}>
                  Create Project
                </Button>
              </div>
            </div>
          ) : (
            <div className="max-w-4xl mx-auto space-y-4">
              <div className="flex items-center justify-between mb-6">
                <h2 className="text-lg font-semibold">{sessions.length} Project{sessions.length !== 1 ? 's' : ''}</h2>
                <Button variant="outline" size="sm" onClick={fetchSessions}>
                  Refresh
                </Button>
              </div>
              {sessions.map((session) => (
                <Card key={session.session_id} className="hover:border-primary/50 transition-colors">
                  <CardHeader>
                    <div className="flex items-start justify-between">
                      <div className="flex-1">
                        <CardTitle className="text-base">{session.description}</CardTitle>
                        <CardDescription className="mt-1">
                          <span className="font-mono text-xs">{session.session_id.slice(0, 8)}</span>
                          <span className="mx-2">•</span>
                          <span className="text-xs">{formatDate(session.created_at)}</span>
                        </CardDescription>
                      </div>
                      <Badge className={`${stateColors[session.state] || 'bg-gray-500'} text-white`}>
                        {session.state}
                      </Badge>
                    </div>
                  </CardHeader>
                  <CardContent>
                    <div className="flex items-center justify-between">
                      <div className="text-xs text-muted-foreground font-mono">
                        {session.project_id}
                      </div>
                      <Button size="sm" onClick={() => handleResume(session.session_id)}>
                        <Play className="w-3.5 h-3.5 mr-1.5" />
                        Resume
                      </Button>
                    </div>
                  </CardContent>
                </Card>
              ))}
            </div>
          )}
        </main>
      </div>
    </div>
  );
};

export default Projects;
