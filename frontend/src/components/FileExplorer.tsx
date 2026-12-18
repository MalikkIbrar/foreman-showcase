import { useState, useEffect } from 'react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { ChevronRight, ChevronDown, File, Folder, FolderOpen, Loader2 } from 'lucide-react';
import { ScrollArea } from '@/components/ui/scroll-area';

interface FileNode {
  name: string;
  path: string;
  type: 'file' | 'directory';
  size?: number;
  children?: FileNode[];
}

interface FileExplorerProps {
  sessionId: string | null;
  isExecuting: boolean;
}

export function FileExplorer({ sessionId, isExecuting }: FileExplorerProps) {
  const [fileTree, setFileTree] = useState<FileNode[]>([]);
  const [loading, setLoading] = useState(false);
  const [selectedFile, setSelectedFile] = useState<string | null>(null);
  const [fileContent, setFileContent] = useState<string>('');
  const [loadingContent, setLoadingContent] = useState(false);
  const [expandedFolders, setExpandedFolders] = useState<Set<string>>(new Set());

  useEffect(() => {
    if (!sessionId) return;

    const fetchFiles = async () => {
      try {
        setLoading(true);
        const response = await fetch(`http://localhost:8000/api/sessions/${sessionId}/files`);
        if (response.ok) {
          const data = await response.json();
          setFileTree(data.tree || []);
        }
      } catch (err) {
        console.error('Failed to fetch files:', err);
      } finally {
        setLoading(false);
      }
    };

    fetchFiles();

    // Poll every 3 seconds while executing
    if (isExecuting) {
      const interval = setInterval(fetchFiles, 3000);
      return () => clearInterval(interval);
    }
  }, [sessionId, isExecuting]);

  const handleFileClick = async (filePath: string) => {
    if (!sessionId) return;

    setSelectedFile(filePath);
    setLoadingContent(true);

    try {
      const response = await fetch(`http://localhost:8000/api/sessions/${sessionId}/files/${filePath}`);
      if (response.ok) {
        const data = await response.json();
        setFileContent(data.content || '');
      }
    } catch (err) {
      console.error('Failed to fetch file content:', err);
      setFileContent('Error loading file content');
    } finally {
      setLoadingContent(false);
    }
  };

  const toggleFolder = (path: string) => {
    setExpandedFolders(prev => {
      const next = new Set(prev);
      if (next.has(path)) {
        next.delete(path);
      } else {
        next.add(path);
      }
      return next;
    });
  };

  const renderNode = (node: FileNode, depth: number = 0) => {
    const isExpanded = expandedFolders.has(node.path);

    if (node.type === 'directory') {
      return (
        <div key={node.path}>
          <div
            className="flex items-center gap-2 py-1 px-2 hover:bg-accent rounded cursor-pointer"
            style={{ paddingLeft: `${depth * 12 + 8}px` }}
            onClick={() => toggleFolder(node.path)}
          >
            {isExpanded ? (
              <ChevronDown className="w-3.5 h-3.5 text-muted-foreground" />
            ) : (
              <ChevronRight className="w-3.5 h-3.5 text-muted-foreground" />
            )}
            {isExpanded ? (
              <FolderOpen className="w-4 h-4 text-blue-500" />
            ) : (
              <Folder className="w-4 h-4 text-blue-500" />
            )}
            <span className="text-sm font-medium">{node.name}</span>
          </div>
          {isExpanded && node.children && (
            <div>
              {node.children.map(child => renderNode(child, depth + 1))}
            </div>
          )}
        </div>
      );
    }

    return (
      <div
        key={node.path}
        className="flex items-center gap-2 py-1 px-2 hover:bg-accent rounded cursor-pointer"
        style={{ paddingLeft: `${depth * 12 + 24}px` }}
        onClick={() => handleFileClick(node.path)}
      >
        <File className="w-4 h-4 text-muted-foreground" />
        <span className="text-sm">{node.name}</span>
        {node.size !== undefined && (
          <span className="text-xs text-muted-foreground ml-auto">
            {formatFileSize(node.size)}
          </span>
        )}
      </div>
    );
  };

  const formatFileSize = (bytes: number): string => {
    if (bytes < 1024) return `${bytes}B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)}KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)}MB`;
  };

  const getLanguage = (filename: string): string => {
    const ext = filename.split('.').pop()?.toLowerCase();
    const langMap: Record<string, string> = {
      js: 'javascript',
      jsx: 'javascript',
      ts: 'typescript',
      tsx: 'typescript',
      py: 'python',
      java: 'java',
      cpp: 'cpp',
      c: 'c',
      go: 'go',
      rs: 'rust',
      rb: 'ruby',
      php: 'php',
      html: 'html',
      css: 'css',
      json: 'json',
      md: 'markdown',
      yaml: 'yaml',
      yml: 'yaml',
      sh: 'bash',
    };
    return langMap[ext || ''] || 'text';
  };

  return (
    <>
      <Card>
        <CardHeader>
          <CardTitle className="text-sm font-semibold flex items-center justify-between">
            <span>Files</span>
            {loading && <Loader2 className="w-4 h-4 animate-spin text-muted-foreground" />}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <ScrollArea className="h-[400px]">
            {fileTree.length === 0 ? (
              <div className="text-center py-8 text-muted-foreground text-sm">
                {loading ? 'Loading files...' : 'No files yet'}
              </div>
            ) : (
              <div className="space-y-0.5">
                {fileTree.map(node => renderNode(node))}
              </div>
            )}
          </ScrollArea>
        </CardContent>
      </Card>

      <Dialog open={selectedFile !== null} onOpenChange={() => setSelectedFile(null)}>
        <DialogContent className="max-w-4xl max-h-[80vh]">
          <DialogHeader>
            <DialogTitle className="font-mono text-sm">{selectedFile}</DialogTitle>
          </DialogHeader>
          <ScrollArea className="h-[60vh]">
            {loadingContent ? (
              <div className="flex items-center justify-center py-12">
                <Loader2 className="w-6 h-6 animate-spin text-muted-foreground" />
              </div>
            ) : (
              <pre className="text-xs bg-muted p-4 rounded-lg overflow-x-auto">
                <code className={`language-${getLanguage(selectedFile || '')}`}>
                  {fileContent}
                </code>
              </pre>
            )}
          </ScrollArea>
        </DialogContent>
      </Dialog>
    </>
  );
}
