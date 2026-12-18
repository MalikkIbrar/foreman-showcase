import { useState, useEffect, useCallback, useRef } from 'react';

export interface SessionData {
  session_id: string;
  project_id: string;
  state: string;
  created_at: number;
}

export interface Event {
  type: string;
  seq: number;
  ts: number;
  data?: any;
  actor?: string;
  content?: string;
  severity?: string;
}

export interface ArchiveManifest {
  total_events: number;
  hot_count: number;
  chunks: Array<{
    chunk_id: string;
    event_count: number;
    start_seq: number;
    end_seq: number;
    timestamp: number;
  }>;
}

export function useSession(sessionId: string | null) {
  const [session, setSession] = useState<SessionData | null>(null);
  const [events, setEvents] = useState<Event[]>([]);
  const [archiveManifest, setArchiveManifest] = useState<ArchiveManifest | null>(null);
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState<string | null>(null);
  
  const wsRef = useRef<WebSocket | null>(null);

  useEffect(() => {
    if (!sessionId) return;

    // Fetch initial session state from API
    fetch(`http://localhost:8000/api/sessions/${sessionId}`)
      .then(res => res.json())
      .then(data => {
        setSession(data);
      })
      .catch(err => {
        console.error('Failed to fetch session:', err);
      });

    // Connect to WebSocket
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${protocol}//${window.location.hostname}:8000/ws/${sessionId}`;
    
    const ws = new WebSocket(wsUrl);
    wsRef.current = ws;

    ws.onopen = () => {
      console.log('WebSocket connected');
      setConnected(true);
      setError(null);
    };

    ws.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);
        
        if (data.type === 'initial_state') {
          // Initial state from server
          setEvents(data.hot_events || []);
          setArchiveManifest(data.archive_manifest);
          if (data.session_state) {
            setSession((prev) => prev ? { ...prev, state: data.session_state } : null);
          }
        } else {
          // New event — filter out token_stream events from the main list
          // (they are handled by the live streaming buffer, not the event log)
          if (data.type === 'token_stream') return;
          setEvents((prev) => {
            const newEvents = [...prev, data];
            // Keep only last 200 events in memory
            return newEvents.slice(-200);
          });
          
          // Update session state when brain_state event arrives
          if (data.type === 'brain_state' && data.state) {
            setSession((prev) => prev ? { ...prev, state: data.state } : null);
          }
        }
      } catch (err) {
        console.error('Failed to parse WebSocket message:', err);
      }
    };

    ws.onerror = (err) => {
      console.error('WebSocket error:', err);
      setError('WebSocket connection error');
      setConnected(false);
    };

    ws.onclose = () => {
      console.log('WebSocket disconnected');
      setConnected(false);
    };

    return () => {
      ws.close();
    };
  }, [sessionId]);

  const sendApproval = useCallback(async (approved: boolean, notes?: string) => {
    if (!sessionId) return;
    
    try {
      const response = await fetch(`http://localhost:8000/api/sessions/${sessionId}/approve`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ approved, notes })
      });
      
      if (!response.ok) {
        throw new Error('Failed to send approval');
      }
    } catch (err) {
      console.error('Failed to send approval:', err);
      setError('Failed to send approval');
    }
  }, [sessionId]);

  const sendChange = useCallback(async (description: string) => {
    if (!sessionId) return;
    
    try {
      const response = await fetch(`http://localhost:8000/api/sessions/${sessionId}/change`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ description })
      });
      
      if (!response.ok) {
        throw new Error('Failed to send change request');
      }
    } catch (err) {
      console.error('Failed to send change request:', err);
      setError('Failed to send change request');
    }
  }, [sessionId]);

  const requestPause = useCallback(async () => {
    if (!sessionId) return;
    
    try {
      const response = await fetch(`http://localhost:8000/api/sessions/${sessionId}/pause`, {
        method: 'POST'
      });
      
      if (!response.ok) {
        throw new Error('Failed to pause session');
      }
    } catch (err) {
      console.error('Failed to pause session:', err);
      setError('Failed to pause session');
    }
  }, [sessionId]);

  const requestResume = useCallback(async () => {
    if (!sessionId) return;
    
    try {
      const response = await fetch(`http://localhost:8000/api/sessions/${sessionId}/resume`, {
        method: 'POST'
      });
      
      if (!response.ok) {
        throw new Error('Failed to resume session');
      }
    } catch (err) {
      console.error('Failed to resume session:', err);
      setError('Failed to resume session');
    }
  }, [sessionId]);

  const loadArchiveChunk = useCallback(async (chunkId: string) => {
    if (!sessionId) return [];
    
    try {
      const response = await fetch(`http://localhost:8000/api/sessions/${sessionId}/events/archive/${chunkId}`);
      
      if (!response.ok) {
        throw new Error('Failed to load archive chunk');
      }
      
      const data = await response.json();
      return data.events || [];
    } catch (err) {
      console.error('Failed to load archive chunk:', err);
      return [];
    }
  }, [sessionId]);

  return {
    session,
    events,
    archiveManifest,
    connected,
    error,
    sendApproval,
    sendChange,
    requestPause,
    requestResume,
    loadArchiveChunk
  };
}
