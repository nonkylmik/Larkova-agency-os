import { X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Outlet } from "react-router";

import { Button } from "@/components/ui/button";
import { Sidebar } from "@/layouts/Sidebar";
import { Topbar } from "@/layouts/Topbar";

export function AppLayout() {
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

  const drawerRef = useRef<HTMLElement>(null);

  // While the drawer is open, keep keyboard focus inside it; give it back on close.
  useEffect(() => {
    if (!mobileNavOpen) return;
    const opener = document.activeElement;
    const focusable = () => Array.from(drawerRef.current?.querySelectorAll<HTMLElement>("a[href], button") ?? []);
    focusable().at(0)?.focus();

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMobileNavOpen(false);
      if (event.key !== "Tab") return;
      const items = focusable();
      const edge = event.shiftKey ? items.at(0) : items.at(-1);
      if (document.activeElement === edge || !drawerRef.current?.contains(document.activeElement)) {
        event.preventDefault();
        (event.shiftKey ? items.at(-1) : items.at(0))?.focus();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      if (opener instanceof HTMLElement) opener.focus();
    };
  }, [mobileNavOpen]);

  return (
    <div className="ambient-page min-h-dvh bg-background">
      {/* Desktop sidebar */}
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-64 border-r bg-surface lg:block">
        <Sidebar />
      </aside>

      {/* Mobile drawer */}
      {mobileNavOpen && (
        <div className="fixed inset-0 z-40 lg:hidden" role="dialog" aria-modal="true" aria-label="Navigation">
          <button
            type="button"
            tabIndex={-1}
            aria-label="Close navigation"
            className="absolute inset-0 bg-black/70"
            onClick={() => setMobileNavOpen(false)}
          />
          <aside ref={drawerRef} className="relative h-full w-72 max-w-[85vw] border-r bg-surface">
            <Button
              variant="ghost"
              size="icon"
              className="absolute top-3.5 right-3"
              onClick={() => setMobileNavOpen(false)}
              aria-label="Close navigation"
            >
              <X aria-hidden="true" />
            </Button>
            <Sidebar onNavigate={() => setMobileNavOpen(false)} />
          </aside>
        </div>
      )}

      <div className="flex min-h-dvh flex-col lg:pl-64">
        <Topbar onOpenMenu={() => setMobileNavOpen(true)} />
        <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 sm:px-6 lg:px-8 lg:py-8">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
