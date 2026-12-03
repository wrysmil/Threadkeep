import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { Check, ChevronDown } from "lucide-react";

import { cn } from "@/lib/utils";

export interface SelectMenuOption {
  value: string;
  label: string;
  hint?: string;
}

/**
 * 自定义下拉：浮层面板 + 选中勾 + chevron 旋转 + 键盘可达。
 *
 * 原生 ``<select>`` 的弹出层由系统绘制（Windows 上是蓝底原生列表），无法与
 * 面板风格统一；这里用 button + listbox 复刻 teacher_buddy 的 SelectField 形态：
 * 34px 触发器、10px 圆角浮层、选中项带勾、展开时 chevron 旋转 180°。
 */
export function SelectMenu({ value, options, onChange, ariaLabel, className, triggerClassName, align = "start", disabled = false, placeholder }: {
  value: string;
  options: SelectMenuOption[];
  onChange: (value: string) => void;
  ariaLabel: string;
  className?: string;
  triggerClassName?: string;
  align?: "start" | "end";
  disabled?: boolean;
  placeholder?: string;
}) {
  const id = useId();
  const listId = `${id}-list`;
  const rootRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(() => Math.max(0, options.findIndex((option) => option.value === value)));
  const selectedIndex = options.findIndex((option) => option.value === value);
  const expanded = open && !disabled;

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    return () => document.removeEventListener("mousedown", onPointerDown);
  }, [open]);

  useEffect(() => {
    setActive(Math.max(0, selectedIndex));
  }, [selectedIndex]);

  useEffect(() => {
    const menu = listRef.current;
    const item = menu?.children.item(active);
    if (!expanded || !menu || !(item instanceof HTMLElement)) return;
    if (item.offsetTop < menu.scrollTop) menu.scrollTop = item.offsetTop;
    if (item.offsetTop + item.offsetHeight > menu.scrollTop + menu.clientHeight) {
      menu.scrollTop = item.offsetTop + item.offsetHeight - menu.clientHeight;
    }
  }, [active, expanded]);

  const choose = (index: number) => {
    const option = options[index];
    if (option) onChange(option.value);
    setOpen(false);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    const { key } = event;
    if (key === "ArrowDown" || key === "ArrowUp") {
      event.preventDefault();
      if (!expanded) {
        setActive(Math.max(0, selectedIndex));
        setOpen(true);
        return;
      }
      setActive((index) => Math.max(0, Math.min(options.length - 1, index + (key === "ArrowDown" ? 1 : -1))));
    } else if (key === "Home" || key === "End") {
      event.preventDefault();
      setActive(key === "Home" ? 0 : options.length - 1);
      setOpen(true);
    } else if (expanded && (key === "Enter" || key === " ")) {
      event.preventDefault();
      choose(active);
    } else if (expanded && key === "Escape") {
      event.preventDefault();
      setOpen(false);
    }
  };

  return (
    <div ref={rootRef} className={cn("relative", className)}>
      <button
        type="button"
        role="combobox"
        aria-label={ariaLabel}
        aria-expanded={expanded}
        aria-controls={listId}
        aria-activedescendant={expanded ? `${id}-${active}` : undefined}
        disabled={disabled}
        onClick={() => setOpen((previous) => !previous)}
        onKeyDown={onKeyDown}
        className={cn(
          "flex h-8 w-full min-w-0 items-center justify-between gap-2 rounded-control border border-input bg-background px-2.5",
          "text-[12px] text-foreground transition-colors hover:border-foreground/25",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50",
          open && "border-foreground/30",
          triggerClassName,
        )}
      >
        <span className="min-w-0 truncate">
          {selectedIndex >= 0 ? options[selectedIndex].label : (placeholder ?? value)}
        </span>
        <ChevronDown
          aria-hidden
          className={cn(
            "h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform duration-200 ease-out",
            open && "rotate-180",
          )}
        />
      </button>
      {open && (
        <ul
          ref={listRef}
          id={listId}
          role="listbox"
          aria-label={ariaLabel}
          className={cn(
            "motion-scale-in absolute z-50 mt-1.5 max-h-[min(20rem,50dvh)] min-w-[13rem] overflow-y-auto overscroll-contain",
            "rounded-xl border border-border bg-card p-1 shadow-lg shadow-black/5",
            align === "end" ? "right-0" : "left-0",
          )}
        >
          {options.map((option, index) => (
            <li
              key={option.value}
              id={`${id}-${index}`}
              role="option"
              aria-selected={index === selectedIndex}
              data-active={index === active}
              onMouseEnter={() => setActive(index)}
              onClick={() => choose(index)}
              className={cn(
                "flex min-h-8 cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5",
                "text-[12px] text-foreground transition-colors",
                index === active && "bg-muted/70",
                index === selectedIndex && "font-medium text-primary",
              )}
            >
              <span className="min-w-0">
                <span className="block truncate">{option.label}</span>
                {option.hint && <span className="block truncate text-[10px] text-muted-foreground">{option.hint}</span>}
              </span>
              {index === selectedIndex && <Check aria-hidden className="h-3.5 w-3.5 shrink-0 text-primary" />}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
