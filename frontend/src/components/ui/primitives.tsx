/** Small shadcn-style primitives: Card, Badge, Input, Textarea, Separator, Skeleton, Kbd, Label. */
import { cva, type VariantProps } from "class-variance-authority";
import { Separator as SeparatorPrimitive } from "radix-ui";
import * as React from "react";

import { cn } from "@/lib/utils";

export function Card({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="card"
      className={cn("rounded-lg border border-border bg-surface shadow-card", className)}
      {...props}
    />
  );
}

export function CardHeader({ className, ...props }: React.ComponentProps<"div">) {
  return <div className={cn("flex items-start justify-between gap-4 px-5 pt-4 pb-3", className)} {...props} />;
}

export function CardTitle({ className, ...props }: React.ComponentProps<"h3">) {
  return <h3 className={cn("text-[14px] font-semibold tracking-[-0.005em] text-ink", className)} {...props} />;
}

export function CardDescription({ className, ...props }: React.ComponentProps<"p">) {
  return <p className={cn("mt-0.5 text-[12.5px] text-ink-muted", className)} {...props} />;
}

export function CardContent({ className, ...props }: React.ComponentProps<"div">) {
  return <div className={cn("px-5 pb-5", className)} {...props} />;
}

export function CardFooter({ className, ...props }: React.ComponentProps<"div">) {
  return <div className={cn("flex items-center border-t border-border px-5 py-3", className)} {...props} />;
}

export const badgeVariants = cva(
  "inline-flex items-center gap-1 whitespace-nowrap rounded-full border font-medium leading-none [&_svg]:size-3 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        outline: "border-border bg-surface text-ink-secondary",
        muted: "border-transparent bg-muted text-ink-secondary",
        brand: "border-brand/15 bg-brand-soft text-brand",
        solid: "border-transparent bg-brand text-white",
      },
      size: { sm: "h-5 px-1.5 text-[11px]", default: "h-[22px] px-2 text-[11.5px]" },
    },
    defaultVariants: { variant: "outline", size: "default" },
  },
);

export function Badge({ className, variant, size, ...props }: React.ComponentProps<"span"> & VariantProps<typeof badgeVariants>) {
  return <span className={cn(badgeVariants({ variant, size }), className)} {...props} />;
}

export const inputClasses =
  "h-9 w-full min-w-0 rounded-md border border-border bg-surface px-3 text-[13px] text-ink shadow-card " +
  "placeholder:text-ink-faint transition-[border-color,box-shadow] outline-none " +
  "focus-visible:border-brand-ring focus-visible:ring-[3px] focus-visible:ring-brand-ring/25 " +
  "disabled:cursor-not-allowed disabled:opacity-60 aria-invalid:border-bad/60";

export function Input({ className, ...props }: React.ComponentProps<"input">) {
  return <input data-slot="input" className={cn(inputClasses, className)} {...props} />;
}

export function Textarea({ className, ...props }: React.ComponentProps<"textarea">) {
  return <textarea data-slot="textarea" className={cn(inputClasses, "h-auto py-2.5 leading-relaxed", className)} {...props} />;
}

export function Label({ className, ...props }: React.ComponentProps<"label">) {
  return <label className={cn("text-[12.5px] font-medium text-ink-secondary", className)} {...props} />;
}

export function Separator({ className, orientation = "horizontal", ...props }: React.ComponentProps<typeof SeparatorPrimitive.Root>) {
  return (
    <SeparatorPrimitive.Root
      orientation={orientation}
      className={cn("shrink-0 bg-border", orientation === "horizontal" ? "h-px w-full" : "h-full w-px", className)}
      {...props}
    />
  );
}

export function Skeleton({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      aria-hidden
      className={cn(
        "rounded-md bg-[linear-gradient(90deg,var(--color-muted)_0%,var(--color-subtle)_50%,var(--color-muted)_100%)] bg-[length:800px_100%] animate-shimmer",
        className,
      )}
      {...props}
    />
  );
}

export function Kbd({ className, ...props }: React.ComponentProps<"kbd">) {
  return (
    <kbd
      className={cn(
        "inline-flex h-5 min-w-5 items-center justify-center rounded border border-border bg-subtle px-1 font-sans text-[10.5px] font-medium text-ink-muted",
        className,
      )}
      {...props}
    />
  );
}
