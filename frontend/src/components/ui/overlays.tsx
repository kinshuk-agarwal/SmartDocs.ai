/** shadcn-style overlay primitives: Dialog, AlertDialog, DropdownMenu, Tooltip, Select, Tabs. */
import { AlertDialog as AD, Dialog as D, DropdownMenu as DM, Select as SelectPrimitive, Tabs as TabsPrimitive, Tooltip as TT } from "radix-ui";
import { Check, ChevronDown, X } from "lucide-react";
import * as React from "react";

import { cn } from "@/lib/utils";
import { buttonVariants } from "./button";

// --------------------------------------------------------------------------- Dialog

export const Dialog = D.Root;
export const DialogTrigger = D.Trigger;
export const DialogClose = D.Close;

const overlayClasses = "fixed inset-0 z-50 bg-[rgb(27_31_28/0.32)] backdrop-blur-[2px] data-[state=open]:animate-fade-in";

export function DialogContent({
  className, children, hideClose = false, ...props
}: React.ComponentProps<typeof D.Content> & { hideClose?: boolean }) {
  return (
    <D.Portal>
      <D.Overlay className={overlayClasses} />
      <D.Content
        className={cn(
          "fixed top-1/2 left-1/2 z-50 grid max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] max-w-lg -translate-x-1/2 -translate-y-1/2",
          "overflow-hidden rounded-xl border border-border bg-surface shadow-overlay data-[state=open]:animate-pop-in focus:outline-none",
          className,
        )}
        {...props}
      >
        {children}
        {!hideClose && (
          <D.Close className="absolute top-3.5 right-3.5 rounded-md p-1.5 text-ink-muted transition-colors hover:bg-muted hover:text-ink disabled:pointer-events-none disabled:opacity-40">
            <X className="size-4" />
            <span className="sr-only">Close</span>
          </D.Close>
        )}
      </D.Content>
    </D.Portal>
  );
}

export function DialogHeader({ className, ...props }: React.ComponentProps<"div">) {
  return <div className={cn("space-y-1 border-b border-border px-6 pt-5 pb-4", className)} {...props} />;
}

export function DialogTitle({ className, ...props }: React.ComponentProps<typeof D.Title>) {
  return <D.Title className={cn("font-display text-[19px] font-semibold text-ink", className)} {...props} />;
}

export function DialogDescription({ className, ...props }: React.ComponentProps<typeof D.Description>) {
  return <D.Description className={cn("text-[13px] text-ink-muted", className)} {...props} />;
}

export function DialogFooter({ className, ...props }: React.ComponentProps<"div">) {
  return <div className={cn("flex items-center justify-end gap-2 border-t border-border bg-subtle/60 px-6 py-3.5", className)} {...props} />;
}

/** Left-hand slide-over used for the mobile sidebar. */
export function SheetContent({ className, children, ...props }: React.ComponentProps<typeof D.Content>) {
  return (
    <D.Portal>
      <D.Overlay className={overlayClasses} />
      <D.Content
        className={cn("fixed inset-y-0 left-0 z-50 w-72 max-w-[85vw] border-r border-border bg-background shadow-overlay focus:outline-none", className)}
        {...props}
      >
        {children}
      </D.Content>
    </D.Portal>
  );
}

// --------------------------------------------------------------------------- AlertDialog

export const AlertDialog = AD.Root;
export const AlertDialogTrigger = AD.Trigger;

export function AlertDialogContent({ className, ...props }: React.ComponentProps<typeof AD.Content>) {
  return (
    <AD.Portal>
      <AD.Overlay className={overlayClasses} />
      <AD.Content
        className={cn(
          "fixed top-1/2 left-1/2 z-50 w-[calc(100vw-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 overflow-hidden rounded-xl border border-border bg-surface shadow-overlay data-[state=open]:animate-pop-in focus:outline-none",
          className,
        )}
        {...props}
      />
    </AD.Portal>
  );
}

export function AlertDialogTitle({ className, ...props }: React.ComponentProps<typeof AD.Title>) {
  return <AD.Title className={cn("font-display text-[19px] font-semibold text-ink", className)} {...props} />;
}

export function AlertDialogDescription({ className, ...props }: React.ComponentProps<typeof AD.Description>) {
  return <AD.Description className={cn("text-[13px] leading-relaxed text-ink-secondary", className)} {...props} />;
}

export function AlertDialogCancel({ className, ...props }: React.ComponentProps<typeof AD.Cancel>) {
  return <AD.Cancel className={cn(buttonVariants({ variant: "outline" }), className)} {...props} />;
}

export function AlertDialogAction({ className, ...props }: React.ComponentProps<typeof AD.Action>) {
  return <AD.Action className={cn(buttonVariants({ variant: "destructive" }), className)} {...props} />;
}

// --------------------------------------------------------------------------- DropdownMenu

export const DropdownMenu = DM.Root;
export const DropdownMenuTrigger = DM.Trigger;

export function DropdownMenuContent({ className, sideOffset = 6, ...props }: React.ComponentProps<typeof DM.Content>) {
  return (
    <DM.Portal>
      <DM.Content
        sideOffset={sideOffset}
        className={cn(
          "z-50 min-w-44 overflow-hidden rounded-lg border border-border bg-surface p-1 shadow-raised data-[state=open]:animate-pop-in",
          className,
        )}
        {...props}
      />
    </DM.Portal>
  );
}

export function DropdownMenuItem({
  className, tone = "default", ...props
}: React.ComponentProps<typeof DM.Item> & { tone?: "default" | "danger" }) {
  return (
    <DM.Item
      className={cn(
        "relative flex cursor-default items-center gap-2 rounded-md px-2 py-1.5 text-[13px] outline-none select-none [&_svg]:size-4 [&_svg]:shrink-0",
        "data-[disabled]:pointer-events-none data-[disabled]:opacity-45",
        tone === "danger" ? "text-bad-ink data-[highlighted]:bg-bad-soft" : "text-ink data-[highlighted]:bg-subtle [&_svg]:text-ink-muted",
        className,
      )}
      {...props}
    />
  );
}

export function DropdownMenuCheckboxItem({ className, children, ...props }: React.ComponentProps<typeof DM.CheckboxItem>) {
  return (
    <DM.CheckboxItem
      className={cn(
        "relative flex cursor-default items-center gap-2 rounded-md py-1.5 pr-2 pl-8 text-[13px] text-ink outline-none select-none data-[highlighted]:bg-subtle",
        "data-[disabled]:pointer-events-none data-[disabled]:opacity-45",
        className,
      )}
      {...props}
    >
      <span className="absolute left-2 flex size-4 items-center justify-center rounded-[4px] border border-border-strong bg-surface data-[state=checked]:border-brand data-[state=checked]:bg-brand" data-state={props.checked ? "checked" : "unchecked"}>
        <DM.ItemIndicator><Check className="size-3 text-white" strokeWidth={3} /></DM.ItemIndicator>
      </span>
      {children}
    </DM.CheckboxItem>
  );
}

export function DropdownMenuSeparator({ className, ...props }: React.ComponentProps<typeof DM.Separator>) {
  return <DM.Separator className={cn("-mx-1 my-1 h-px bg-border", className)} {...props} />;
}

export function DropdownMenuLabel({ className, ...props }: React.ComponentProps<typeof DM.Label>) {
  return <DM.Label className={cn("px-2 py-1.5 text-[11px] font-medium tracking-wide text-ink-muted uppercase", className)} {...props} />;
}

// --------------------------------------------------------------------------- Tooltip

export const TooltipProvider = TT.Provider;

export function Tooltip({
  content, children, side = "top", align = "center",
}: { content: React.ReactNode; children: React.ReactNode; side?: "top" | "bottom" | "left" | "right"; align?: "start" | "center" | "end" }) {
  if (content === null || content === undefined || content === "") return <>{children}</>;
  return (
    <TT.Root delayDuration={250}>
      <TT.Trigger asChild>{children}</TT.Trigger>
      <TT.Portal>
        <TT.Content
          side={side}
          align={align}
          sideOffset={6}
          className="z-50 max-w-72 rounded-md bg-ink px-2.5 py-1.5 text-[12px] leading-snug text-white shadow-raised data-[state=delayed-open]:animate-fade-in"
        >
          {content}
        </TT.Content>
      </TT.Portal>
    </TT.Root>
  );
}

// --------------------------------------------------------------------------- Select

export interface SelectOption {
  value: string;
  label: React.ReactNode;
}

export function Select({
  value, onValueChange, options, ariaLabel, className, prefix, disabled,
}: {
  value: string;
  onValueChange: (value: string) => void;
  options: SelectOption[];
  ariaLabel: string;
  className?: string;
  prefix?: React.ReactNode;
  disabled?: boolean;
}) {
  return (
    <SelectPrimitive.Root value={value} onValueChange={onValueChange} disabled={disabled}>
      <SelectPrimitive.Trigger
        aria-label={ariaLabel}
        className={cn(
          "inline-flex h-9 items-center justify-between gap-2 rounded-md border border-border bg-surface px-3 text-[13px] text-ink shadow-card",
          "outline-none hover:border-border-strong focus-visible:border-brand-ring focus-visible:ring-[3px] focus-visible:ring-brand-ring/25 disabled:opacity-50",
          className,
        )}
      >
        <span className="flex min-w-0 items-center gap-1.5 truncate">
          {prefix && <span className="text-ink-muted">{prefix}</span>}
          <SelectPrimitive.Value />
        </span>
        <SelectPrimitive.Icon>
          <ChevronDown className="size-3.5 text-ink-muted" />
        </SelectPrimitive.Icon>
      </SelectPrimitive.Trigger>
      <SelectPrimitive.Portal>
        <SelectPrimitive.Content
          position="popper"
          sideOffset={6}
          className="z-50 max-h-80 min-w-[var(--radix-select-trigger-width)] overflow-hidden rounded-lg border border-border bg-surface p-1 shadow-raised data-[state=open]:animate-pop-in"
        >
          <SelectPrimitive.Viewport>
            {options.map((opt) => (
              <SelectPrimitive.Item
                key={opt.value}
                value={opt.value}
                className="relative flex cursor-default items-center rounded-md py-1.5 pr-8 pl-2 text-[13px] text-ink outline-none select-none data-[highlighted]:bg-subtle"
              >
                <SelectPrimitive.ItemText>{opt.label}</SelectPrimitive.ItemText>
                <SelectPrimitive.ItemIndicator className="absolute right-2">
                  <Check className="size-3.5 text-brand" />
                </SelectPrimitive.ItemIndicator>
              </SelectPrimitive.Item>
            ))}
          </SelectPrimitive.Viewport>
        </SelectPrimitive.Content>
      </SelectPrimitive.Portal>
    </SelectPrimitive.Root>
  );
}

// --------------------------------------------------------------------------- Tabs

export const Tabs = TabsPrimitive.Root;

export function TabsList({ className, variant = "underline", ...props }: React.ComponentProps<typeof TabsPrimitive.List> & { variant?: "underline" | "pill" }) {
  return (
    <TabsPrimitive.List
      data-variant={variant}
      className={cn(
        "group/tabs flex items-center",
        variant === "underline" ? "gap-5 border-b border-border" : "gap-1 rounded-lg bg-muted/70 p-1",
        className,
      )}
      {...props}
    />
  );
}

export function TabsTrigger({ className, ...props }: React.ComponentProps<typeof TabsPrimitive.Trigger>) {
  return (
    <TabsPrimitive.Trigger
      className={cn(
        "inline-flex items-center gap-1.5 text-[13px] font-medium whitespace-nowrap text-ink-muted transition-colors outline-none select-none hover:text-ink [&_svg]:size-4",
        "group-data-[variant=underline]/tabs:-mb-px group-data-[variant=underline]/tabs:border-b-2 group-data-[variant=underline]/tabs:border-transparent group-data-[variant=underline]/tabs:pt-1 group-data-[variant=underline]/tabs:pb-2.5",
        "group-data-[variant=underline]/tabs:data-[state=active]:border-brand group-data-[variant=underline]/tabs:data-[state=active]:text-ink",
        "group-data-[variant=pill]/tabs:h-7 group-data-[variant=pill]/tabs:rounded-md group-data-[variant=pill]/tabs:px-2.5",
        "group-data-[variant=pill]/tabs:data-[state=active]:bg-surface group-data-[variant=pill]/tabs:data-[state=active]:text-ink group-data-[variant=pill]/tabs:data-[state=active]:shadow-card",
        "focus-visible:ring-2 focus-visible:ring-brand-ring focus-visible:rounded-sm",
        className,
      )}
      {...props}
    />
  );
}

export function TabsContent({ className, ...props }: React.ComponentProps<typeof TabsPrimitive.Content>) {
  return <TabsPrimitive.Content className={cn("outline-none data-[state=active]:animate-fade-in", className)} {...props} />;
}
