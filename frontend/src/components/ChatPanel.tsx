import { useState, useEffect, useRef } from 'react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { ScrollArea } from '@/components/ui/scroll-area';
import { MessageSquare, Send, Loader2 } from 'lucide-react';
import { Event } from '@/hooks/useSession';

interface ChatMessage {
  role: 'user' | 'brain';
  content: string;
  timestamp: number;
}

interface ChatPanelProps {
  sessionId: string | null;
  events: Event[];
}

export function ChatPanel({ sessionId, events }: ChatPanelProps) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);

  // Listen for brain_chat WebSocket events
  useEffect(() => {
    const chatEvents = events.filter(e => e.type === 'brain_chat');
    chatEvents.forEach(event => {
      const data = event.data || event;
      
      // Check if we already have this message
      const messageExists = messages.some(
        m => m.role === 'user' && 
        m.content === data.message && 
        Math.abs(m.timestamp - event.ts) < 1000
      );

      if (!messageExists && data.message && data.response) {
        setMessages(prev => [
          ...prev,
          {
            role: 'user',
            content: data.message,
            timestamp: event.ts || Date.now()
          },
          {
            role: 'brain',
            content: data.response,
            timestamp: event.ts || Date.now()
          }
        ]);
      }
    });
  }, [events]);

  // Auto-scroll to bottom when new messages arrive
  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages]);

  const handleSend = async () => {
    if (!sessionId || !input.trim() || sending) return;

    const userMessage = input.trim();
    setInput('');
    setSending(true);

    // Add user message immediately
    const userMsg: ChatMessage = {
      role: 'user',
      content: userMessage,
      timestamp: Date.now()
    };
    setMessages(prev => [...prev, userMsg]);

    try {
      const response = await fetch(`http://localhost:8000/api/sessions/${sessionId}/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: userMessage })
      });

      if (response.ok) {
        const data = await response.json();
        
        // Add Brain response
        const brainMsg: ChatMessage = {
          role: 'brain',
          content: data.response,
          timestamp: Date.now()
        };
        setMessages(prev => [...prev, brainMsg]);
      } else {
        // Error response
        const brainMsg: ChatMessage = {
          role: 'brain',
          content: 'Sorry, I encountered an error processing your message.',
          timestamp: Date.now()
        };
        setMessages(prev => [...prev, brainMsg]);
      }
    } catch (err) {
      console.error('Failed to send chat message:', err);
      const brainMsg: ChatMessage = {
        role: 'brain',
        content: 'Sorry, I could not connect to the server.',
        timestamp: Date.now()
      };
      setMessages(prev => [...prev, brainMsg]);
    } finally {
      setSending(false);
    }
  };

  const handleKeyPress = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const formatTime = (timestamp: number) => {
    const date = new Date(timestamp);
    return date.toLocaleTimeString('en-US', { 
      hour: '2-digit', 
      minute: '2-digit' 
    });
  };

  if (!sessionId) {
    return null;
  }

  return (
    <Card className="flex flex-col h-[600px]">
      <CardHeader className="pb-3">
        <CardTitle className="text-sm font-semibold flex items-center gap-2">
          <MessageSquare className="w-4 h-4" />
          Chat with Brain
        </CardTitle>
      </CardHeader>
      <CardContent className="flex-1 flex flex-col p-0 overflow-hidden">
        <ScrollArea className="flex-1 px-4" ref={scrollRef}>
          {messages.length === 0 ? (
            <div className="flex items-center justify-center h-full text-center py-8">
              <div className="text-muted-foreground text-sm">
                <MessageSquare className="w-8 h-8 mx-auto mb-2 opacity-50" />
                <p>Ask Brain about the project</p>
                <p className="text-xs mt-1">Available during and after execution</p>
              </div>
            </div>
          ) : (
            <div className="space-y-4 py-4">
              {messages.map((msg, idx) => (
                <div
                  key={idx}
                  className={`flex ${msg.role === 'user' ? 'justify-end' : 'justify-start'}`}
                >
                  <div
                    className={`max-w-[80%] rounded-lg px-3 py-2 ${
                      msg.role === 'user'
                        ? 'bg-teal-500/20 text-teal-100 border border-teal-500/30'
                        : 'bg-muted text-foreground'
                    }`}
                  >
                    <div className="text-sm whitespace-pre-wrap break-words">
                      {msg.content}
                    </div>
                    <div className={`text-[10px] mt-1 ${
                      msg.role === 'user' ? 'text-teal-300/70' : 'text-muted-foreground'
                    }`}>
                      {formatTime(msg.timestamp)}
                    </div>
                  </div>
                </div>
              ))}
              {sending && (
                <div className="flex justify-start">
                  <div className="bg-muted rounded-lg px-3 py-2">
                    <Loader2 className="w-4 h-4 animate-spin text-muted-foreground" />
                  </div>
                </div>
              )}
            </div>
          )}
        </ScrollArea>
        
        <div className="border-t p-4">
          <div className="flex gap-2">
            <Input
              placeholder="Ask Brain anything..."
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyPress={handleKeyPress}
              disabled={sending}
              className="flex-1"
            />
            <Button
              size="icon"
              onClick={handleSend}
              disabled={!input.trim() || sending}
            >
              {sending ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Send className="w-4 h-4" />
              )}
            </Button>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
