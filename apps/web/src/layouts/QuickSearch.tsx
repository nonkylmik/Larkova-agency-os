import { useQuery } from "@tanstack/react-query";
import { Building2, Search } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { type KeyboardEvent, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "react-router";

import { allNavItems } from "@/app/navigation";
import { clientsKey } from "@/hooks/query-keys";
import { cn } from "@/lib/utils";
import { clientsService } from "@/services/clients";

interface SearchResult {
  path: string;
  label: string;
  hint: string;
  icon: LucideIcon;
}

const pageResults: readonly SearchResult[] = allNavItems.map((item) => ({
  path: item.path,
  label: item.label,
  hint: item.implemented ? "Page" : `Planned · ${item.milestone}`,
  icon: item.icon,
}));

function SearchDialog({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const listRef = useRef<HTMLUListElement>(null);
  // The same list the Clients page uses: the API returns only clients this user may see.
  const clients = useQuery({ queryKey: clientsKey, queryFn: ({ signal }) => clientsService.list(signal) });

  const term = query.trim().toLowerCase();
  const results = [
    ...pageResults,
    ...(clients.data ?? []).map((client) => ({
      path: `/clients/${client.id}`,
      label: client.name,
      hint: "Client",
      icon: Building2,
    })),
  ].filter((result) => result.label.toLowerCase().includes(term));
  const active = Math.min(activeIndex, results.length - 1);

  useEffect(() => {
    listRef.current?.children[active]?.scrollIntoView?.({ block: "nearest" });
  }, [active]);

  const open = (result: SearchResult | undefined) => {
    if (!result) return;
    onClose();
    navigate(result.path);
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === "Escape") onClose();
    else if (event.key === "Enter") open(results[active]);
    else if (event.key === "ArrowDown") setActiveIndex(Math.min(active + 1, results.length - 1));
    else if (event.key === "ArrowUp") setActiveIndex(Math.max(active - 1, 0));
    // The input is the only tab stop, so keeping focus here is the focus trap.
    else if (event.key !== "Tab") return;
    event.preventDefault();
  };

  return createPortal(
    <div className="fixed inset-0 z-50 px-4 pt-[12vh]" role="dialog" aria-modal="true" aria-label="Search">
      <div className="absolute inset-0 bg-black/70" aria-hidden="true" onClick={onClose} />
      <div className="relative mx-auto flex max-h-[70vh] w-full max-w-lg flex-col overflow-hidden rounded-xl border bg-popover">
        <div className="flex items-center gap-3 border-b px-4 focus-within:border-primary">
          <Search className="size-4 shrink-0 text-primary" aria-hidden="true" />
          <input
            autoFocus
            role="combobox"
            aria-label="Search pages and clients"
            aria-expanded="true"
            aria-controls="quick-search-results"
            aria-activedescendant={results.length > 0 ? `quick-search-${active}` : undefined}
            autoComplete="off"
            placeholder="Search pages and clients"
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setActiveIndex(0);
            }}
            onKeyDown={onKeyDown}
            className="h-12 w-full bg-transparent text-sm shadow-none outline-none placeholder:text-subtle"
          />
        </div>
        <ul ref={listRef} id="quick-search-results" role="listbox" aria-label="Results" className="overflow-y-auto p-2 empty:hidden">
          {results.map((result, index) => (
            <li
              key={result.path}
              id={`quick-search-${index}`}
              role="option"
              aria-selected={index === active}
              onMouseMove={() => setActiveIndex(index)}
              // Keep focus in the input so the click is not lost to a blur.
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => open(result)}
              className={cn(
                "relative flex cursor-pointer items-center gap-3 rounded-md px-3 py-2.5 text-sm",
                index === active && "edge-rail bg-primary/12",
              )}
            >
              <result.icon
                className={cn("size-4 shrink-0", index === active ? "text-primary" : "text-muted-foreground")}
                aria-hidden="true"
              />
              <span className="min-w-0 flex-1 truncate">{result.label}</span>
              <span className="shrink-0 text-xs text-muted-foreground">{result.hint}</span>
            </li>
          ))}
        </ul>
        {clients.isError ? (
          <p className="border-t px-4 py-3 text-xs text-muted-foreground">Clients could not be loaded. Showing pages only.</p>
        ) : clients.isPending ? (
          <p className="border-t px-4 py-3 text-xs text-muted-foreground">Loading clients…</p>
        ) : (
          results.length === 0 && (
            <p className="px-4 py-6 text-center text-sm text-muted-foreground">No pages or clients match “{query.trim()}”.</p>
          )
        )}
      </div>
    </div>,
    document.body,
  );
}

/** Jump to a page or an accessible client. Filters data the user can already list; no search API. */
export function QuickSearch() {
  const [isOpen, setIsOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const close = () => {
    setIsOpen(false);
    triggerRef.current?.focus();
  };

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        aria-label="Search"
        aria-haspopup="dialog"
        onClick={() => setIsOpen(true)}
        className="inline-flex size-9 shrink-0 items-center justify-center gap-2 rounded-md text-sm text-subtle transition-colors hover:text-foreground md:w-52 md:justify-start md:border md:border-input md:bg-background md:px-3 md:hover:border-subtle"
      >
        <Search className="size-4" aria-hidden="true" />
        <span className="hidden md:inline">Search</span>
      </button>
      {isOpen && <SearchDialog onClose={close} />}
    </>
  );
}
