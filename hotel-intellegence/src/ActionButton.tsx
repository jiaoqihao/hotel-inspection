import { useRef, useState, type ComponentProps, type MouseEvent } from 'react';

type Props = Omit<ComponentProps<'button'>, 'onClick'> & {
  onClick: (event: MouseEvent<HTMLButtonElement>) => Promise<unknown>;
};

/** Keep the original label, width and submit semantics throughout an async click. */
export function ActionButton({onClick, disabled, style, ...props}: Props) {
  const lock = useRef(false);
  const [width,setWidth] = useState<number>();
  async function activate(event: MouseEvent<HTMLButtonElement>) {
    if (lock.current) { event.preventDefault(); return; }
    lock.current = true;
    setWidth(event.currentTarget.getBoundingClientRect().width);
    try {
      await onClick(event);
    } finally {
      lock.current = false;
      setWidth(undefined);
    }
  }
  return <button {...props} style={width === undefined ? style : {...style, inlineSize:width}}
    disabled={disabled || width !== undefined} aria-busy={width !== undefined || props['aria-busy']} onClick={activate}/>;
}
