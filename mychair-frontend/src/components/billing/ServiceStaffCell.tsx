import React, { useState } from 'react';
import {
  FloatingPortal,
  autoUpdate,
  flip,
  offset,
  shift,
  useDismiss,
  useFloating,
  useFocus,
  useHover,
  useInteractions,
  useRole,
} from '@floating-ui/react';

export interface ServiceStaffCellProps {
  staffText?: string | null;
  tooltipTitle?: string;
}

/**
 * Renders comma-separated staff names on a single line with CSS ellipsis truncation
 * and a portal-based hover tooltip showing the complete staff list.
 */
export const ServiceStaffCell: React.FC<ServiceStaffCellProps> = ({
  staffText,
  tooltipTitle = 'Service By',
}) => {
  const [open, setOpen] = useState(false);

  const { refs, floatingStyles, context } = useFloating({
    open,
    onOpenChange: setOpen,
    placement: 'top-start',
    whileElementsMounted: autoUpdate,
    middleware: [offset(6), flip(), shift({ padding: 8 })],
  });

  const hover = useHover(context, { move: false });
  const focus = useFocus(context);
  const dismiss = useDismiss(context);
  const role = useRole(context, { role: 'tooltip' });

  const { getReferenceProps, getFloatingProps } = useInteractions([
    hover,
    focus,
    dismiss,
    role,
  ]);

  const normalized = (staffText ?? '').trim();
  if (!normalized || normalized === '-') {
    return <span>-</span>;
  }

  return (
    <>
      <span
        ref={refs.setReference}
        {...getReferenceProps()}
        className="block max-w-[140px] sm:max-w-[160px] md:max-w-[180px] truncate"
      >
        {normalized}
      </span>
      {open && (
        <FloatingPortal>
          <div
            ref={refs.setFloating}
            style={floatingStyles}
            {...getFloatingProps()}
            className="pointer-events-none z-50 max-w-xs rounded-xl bg-gray-900 px-3 py-2 text-xs font-normal text-white shadow-xl break-words whitespace-normal"
          >
            <div className="mb-0.5 text-[10px] font-semibold uppercase tracking-wider text-amber-300">
              {tooltipTitle}
            </div>
            <div>{normalized}</div>
          </div>
        </FloatingPortal>
      )}
    </>
  );
};

export default ServiceStaffCell;
