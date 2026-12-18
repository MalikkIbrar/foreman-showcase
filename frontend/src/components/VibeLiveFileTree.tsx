import { useState, useEffect, useRef } from 'react';
import { File, Folder, FolderOpen, ChevronRight, ChevronDown } from 'lucide-react';
import { ScrollArea } from '@/components/ui/scroll-area';
import { cn } from '@/lib/utils';

interface FileNode {
  name: string;
  path: string;
  type: 'file' | 'directory';
  size?: number;
  children?: FileNode[];
  isNew?: boolean;   // fade-in animation
  isModified?: boolean; // pulse animation
}

interface VibeLiveFileTreeProps {
  sessionId: string | null;
  onFileSelect: (path: string) => void;
  selectedFile: string | null;
  recentlyWritten: string[];
}

function FileTreeNode({
  node,
  depth,
  onSelect,
  selectedFile,
}: {
  node: FileNode;
  depth: number;
  onSelect: (path: string) => void;
  selectedFile: string | null;
}) {
  const [expanded, setExpanded] = useState(true);
  const isSelected = selectedFile === node.path;

  if (node.type === 'directory') {
    return (
      <div>
        <button
          onClick={() => setExpanded((e) => !e)}
          className={cn(
            'flex items-center gap-1.5 w-full text-left px-2 py-1 rounded text-sm hover:bg-muted/50 transition-colors',
            'text-muted-foreground'
          )}
          style={{ paddingLeft: `${8 + depth * 12}px` }}
        >
          {expanded ? (
            <ChevronDown className="w-3 h-3 shrink-0" />
          ) : (
            <ChevronRight className="w-3 h-3 shrink-0" />
          )}
          {expanded ? (
            <FolderOpen className="w-3.5 h-3.5 shrink-0 text-yellow-500" />
          ) : (
            <Folder className="w-3.5 h-3.5 shrink-0 text-yellow-500" />
          )}
          <span className="truncate">{node.name}</span>
        </button>
        {expanded && node.children?.map((child) => (
          <FileTreeNode
            key={child.path}
            node={child}
            depth={depth + 1}
            onSelect={onSelect}
            selectedFile={selectedFile}
          />
        ))}
      </div>
    );
  }

  return (
    <button
      onClick={() => onSelect(node.path)}
      className={cn(
        'flex items-center gap-1.5 w-full text-left px-2 py-1 rounded text-sm transition-all duration-300',
        isSelected ? 'bg-primary/10 text-primary' : 'hover:bg-muted/50 text-foreground',
        node.isNew && 'animate-in fade-in slide-in-from-left-2 duration-500',
        node.isModified && 'ring-1 ring-primary/40'
      )}
      style={{ paddingLeft: `${8 + depth * 12}px` }}
    >
      <File className="w-3.5 h-3.5 shrink-0 text-muted-foreground" />
      <span className="truncate">{node.name}</span>
      {node.size !== undefined && (
        <span className="ml-auto text-xs text-muted-foreground shrink-0">
          {node.size < 1024 ? `${node.size}B` : `${(node.size / 1024).toFixed(1)}K`}
        </span>
      )}
    </button>
  );
}

export function VibeLiveFileTree({
  sessionId,
  onFileSelect,
  selectedFile,
  recentlyWritten,
}: VibeLiveFileTreeProps) {
  const [tree, setTree] = useState<FileNode[]>([]);
  const [loading, setLoading] = useState(false);
  const prevPathsRef = useRef<Set<string>>(new Set());
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const fetchTree = async () => {
    if (!sessionId) return;
    try {
      const res = await fetch(`/api/sessions/${sessionId}/files`);
      if (!res.ok) return;
      const data = await res.json();
      const nodes: FileNode[] = data.tree || [];

      // Mark new files for animation
      const markNew = (items: FileNode[]): FileNode[] =>
        items.map((item) => ({
          ...item,
          isNew: !prevPathsRef.current.has(item.path),
          isModified: recentlyWritten.includes(item.path),
          children: item.children ? markNew(item.children) : undefined,
        }));

      const marked = markNew(nodes);

      // Update known paths
      const collectPaths = (items: FileNode[]) => {
        items.forEach((item) => {
          prevPathsRef.current.add(item.path);
          if (item.children) collectPaths(item.children);
        });
      };
      collectPaths(nodes);

      setTree(marked);
    } catch {
      // silently ignore — backend may not be ready
    }
  };

  useEffect(() => {
    if (!sessionId) {
      setTree([]);
      return;
    }
    setLoading(true);
    fetchTree().finally(() => setLoading(false));

    // Poll every 3s while session is active
    pollRef.current = setInterval(fetchTree, 3000);
    return () => {
      if (pollRef.current) clearInterval(pollRef.current);
    };
  }, [sessionId]);

  // Re-fetch immediately when a file is written
  useEffect(() => {
    if (recentlyWritten.length > 0) fetchTree();
  }, [recentlyWritten]);

  return (
    <div className="flex flex-col h-full bg-background">
      <div className="h-14 flex items-center px-4 border-b border-border shrink-0">
        <span className="text-sm font-semibold">Live File Tree</span>
        {loading && (
          <div className="ml-2 w-2 h-2 rounded-full bg-primary animate-pulse" />
        )}
        {tree.length > 0 && (
          <span className="ml-auto text-xs text-muted-foreground">
            {countFiles(tree)} files
          </span>
        )}
      </div>

      <ScrollArea className="flex-1">
        <div className="py-2">
          {tree.length === 0 ? (
            <div className="text-center text-muted-foreground text-xs py-8 px-4">
              {sessionId ? 'Waiting for files...' : 'Start a project to see files here'}
            </div>
          ) : (
            tree.map((node) => (
              <FileTreeNode
                key={node.path}
                node={node}
                depth={0}
                onSelect={onFileSelect}
                selectedFile={selectedFile}
              />
            ))
          )}
        </div>
      </ScrollArea>
    </div>
  );
}

function countFiles(nodes: FileNode[]): number {
  return nodes.reduce((acc, n) => {
    if (n.type === 'file') return acc + 1;
    return acc + (n.children ? countFiles(n.children) : 0);
  }, 0);
}
