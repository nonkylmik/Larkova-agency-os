import { Link } from "react-router";

import { buttonVariants } from "@/components/ui/button";

export function NotFoundPage() {
  return (
    <div className="flex flex-col items-start gap-4 py-16">
      <p className="text-sm font-medium text-primary">404</p>
      <h1 className="text-[22px] sm:text-2xl font-semibold tracking-tight">Page not found</h1>
      <p className="text-sm text-muted-foreground">This page does not exist in Larkova Agency OS.</p>
      <Link to="/dashboard" className={buttonVariants({ variant: "outline" })}>
        Back to overview
      </Link>
    </div>
  );
}
