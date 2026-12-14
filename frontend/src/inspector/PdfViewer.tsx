import type { PDFDocumentProxy, RenderTask } from "pdfjs-dist";
import {
  type KeyboardEvent,
  type MouseEvent,
  type PointerEvent,
  type ReactNode,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { PageField, useDebounced, useElementSize } from "./PdfControls";
import type { Box } from "./parserBlocks";

// One PDF page that can be switched, zoomed and panned. Everything drawn over the page
// is a child, placed in percentages of the page, so it follows any zoom.

type Zoom = { mode: "width" } | { mode: "page" } | { mode: "scale"; scale: number };

const CSS_PX_PER_POINT = 96 / 72;
const MIN_SCALE = 0.25;
const MAX_SCALE = 6;
const MAX_PIXEL_RATIO = 2;
// One RGBA bitmap of this many pixels is about 64 MB. A letter page at 600% and two
// device pixels would be about 500 MB, so the scale is reduced once a page would pass this.
const MAX_BITMAP_PIXELS = 16000000;

// Scale that draws `cssWidth` at `ratio` device pixels, or less when that bitmap would pass
// the pixel cap. The page element stays the requested size, so only a deep zoom is stretched.
export function bitmapScale(
  pageWidth: number,
  pageHeight: number,
  cssWidth: number,
  ratio: number,
): number {
  const scale = (cssWidth / pageWidth) * ratio;
  const pixels = pageWidth * scale * (pageHeight * scale);
  if (pixels <= MAX_BITMAP_PIXELS) {
    return scale;
  }
  return scale * Math.sqrt(MAX_BITMAP_PIXELS / pixels);
}

function isCancelledRender(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    "name" in error &&
    error.name === "RenderingCancelledException"
  );
}

type PdfViewerProps = {
  pdf: PDFDocumentProxy;
  page: number;
  onPage: (page: number) => void;
  // Scrolls this box to the middle of the view when `key` changes.
  focus?: { box: Box; key: string } | null;
  // Extra controls on the toolbar, after the zoom controls.
  toolbar?: ReactNode;
  // A click on the page that hit nothing: drop the current selection.
  onClear?: () => void;
  children?: ReactNode;
};

// Where the page frame starts inside the scrolled content. offsetLeft and offsetTop are not
// that: the scroller is not the frame's offset parent, so they count the toolbar above it too.
function frameOrigin(scroller: HTMLElement, frame: HTMLElement) {
  const a = scroller.getBoundingClientRect();
  const b = frame.getBoundingClientRect();
  return {
    left: b.left - a.left + scroller.scrollLeft,
    top: b.top - a.top + scroller.scrollTop,
  };
}

export function PdfViewer({
  pdf,
  page,
  onPage,
  focus,
  toolbar,
  onClear,
  children,
}: PdfViewerProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const frameRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const area = useElementSize(scrollRef);
  const [zoom, setZoom] = useState<Zoom>({ mode: "width" });
  const [size, setSize] = useState<{ w: number; h: number; page: number } | null>(null);
  // The point of the page to keep still while zooming: as fractions of the page, and where in
  // the view it sits (cx, cy). The middle of the view, or the cursor.
  const anchor = useRef<{ fx: number; fy: number; cx: number; cy: number } | null>(null);

  const pageCount = pdf.numPages;

  useEffect(() => {
    let stopped = false;
    setRenderError(null);
    pdf.getPage(page).then(
      (loaded) => {
        if (stopped) {
          return;
        }
        const viewport = loaded.getViewport({ scale: 1 });
        setSize({ w: viewport.width, h: viewport.height, page });
      },
      () => {
        if (!stopped) {
          setSize(null);
          setRenderError(`Could not render page ${page} of the PDF.`);
        }
      },
    );
    return () => {
      stopped = true;
    };
  }, [pdf, page]);

  const natural = size === null ? 0 : size.w * CSS_PX_PER_POINT;
  const padding = 24;
  const availableWidth = Math.max(200, area.width - padding);
  const availableHeight = Math.max(200, area.height - padding);
  let cssWidth = 0;
  if (size !== null) {
    if (zoom.mode === "width") {
      cssWidth = availableWidth;
    } else if (zoom.mode === "page") {
      cssWidth = Math.min(availableWidth, (availableHeight * size.w) / size.h);
    } else {
      cssWidth = natural * zoom.scale;
    }
  }
  const effectiveScale = natural === 0 ? 1 : cssWidth / natural;
  const drawWidth = useDebounced(Math.round(cssWidth), 150);

  // The whole page is drawn once for this width. Panning only scrolls that canvas. A new zoom
  // waits out the debounce, then replaces the bitmap. The draw goes to an offscreen canvas so
  // a cancelled zoom leaves the page that is already on screen.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (canvas === null || drawWidth === 0) {
      return;
    }
    let stopped = false;
    let task: RenderTask | null = null;
    setRenderError(null);
    (async () => {
      const loaded = await pdf.getPage(page);
      if (stopped) {
        return;
      }
      const base = loaded.getViewport({ scale: 1 });
      const ratio = Math.min(window.devicePixelRatio || 1, MAX_PIXEL_RATIO);
      const viewport = loaded.getViewport({
        scale: bitmapScale(base.width, base.height, drawWidth, ratio),
      });
      const bitmap = document.createElement("canvas");
      bitmap.width = Math.max(1, Math.floor(viewport.width));
      bitmap.height = Math.max(1, Math.floor(viewport.height));
      task = loaded.render({ canvas: bitmap, viewport });
      await task.promise;
      if (stopped) {
        return;
      }
      canvas.width = bitmap.width;
      canvas.height = bitmap.height;
      canvas.getContext("2d")?.drawImage(bitmap, 0, 0);
    })().catch((error: unknown) => {
      if (stopped || isCancelledRender(error)) {
        return;
      }
      setRenderError(`Could not render page ${page} of the PDF.`);
    });
    return () => {
      stopped = true;
      task?.cancel();
    };
  }, [pdf, page, drawWidth]);

  // `at` is a pointer position: the point under it stays under it. Without it, the middle does.
  function changeZoom(next: Zoom, at?: { x: number; y: number }) {
    const scroller = scrollRef.current;
    const frame = frameRef.current;
    if (scroller !== null && frame !== null && frame.offsetWidth > 0) {
      const origin = frameOrigin(scroller, frame);
      const view = scroller.getBoundingClientRect();
      const cx = at ? at.x - view.left : scroller.clientWidth / 2;
      const cy = at ? at.y - view.top : scroller.clientHeight / 2;
      anchor.current = {
        fx: (scroller.scrollLeft + cx - origin.left) / frame.offsetWidth,
        fy: (scroller.scrollTop + cy - origin.top) / frame.offsetHeight,
        cx,
        cy,
      };
    }
    setZoom(next);
  }
  function zoomBy(factor: number, at?: { x: number; y: number }) {
    const scale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, effectiveScale * factor));
    changeZoom({ mode: "scale", scale }, at);
  }

  // After a zoom, the point that was in the middle of the view stays there.
  // biome-ignore lint/correctness/useExhaustiveDependencies: runs when the page width changes.
  useLayoutEffect(() => {
    const scroller = scrollRef.current;
    const frame = frameRef.current;
    const kept = anchor.current;
    if (scroller === null || frame === null || kept === null) {
      return;
    }
    anchor.current = null;
    const origin = frameOrigin(scroller, frame);
    scroller.scrollLeft = origin.left + kept.fx * frame.offsetWidth - kept.cx;
    scroller.scrollTop = origin.top + kept.fy * frame.offsetHeight - kept.cy;
  }, [cssWidth]);

  // Ctrl and the wheel zoom. The listener is not passive so the browser's own zoom is stopped.
  // Keep zoomBy in a ref so the listener binds once on mount instead of every render.
  const zoomByRef = useRef(zoomBy);
  zoomByRef.current = zoomBy;
  useEffect(() => {
    const scroller = scrollRef.current;
    if (scroller === null) {
      return;
    }
    function onWheel(event: WheelEvent) {
      if (!event.ctrlKey) {
        return;
      }
      event.preventDefault();
      zoomByRef.current(Math.exp(-event.deltaY * 0.0015), { x: event.clientX, y: event.clientY });
    }
    scroller.addEventListener("wheel", onWheel, { passive: false });
    return () => scroller.removeEventListener("wheel", onWheel);
  }, []);

  // Scroll a target into the middle, once per target and page, when the page has its own size.
  // Until then the frame still has the size of the page before, and the scroll would be off.
  const sized = size?.page === page;
  const focused = useRef("");
  const focusKey = focus ? `${focus.key}@${page}` : "";
  useLayoutEffect(() => {
    const scroller = scrollRef.current;
    const frame = frameRef.current;
    if (focus == null || scroller === null || frame === null || cssWidth === 0 || !sized) {
      return;
    }
    if (focused.current === focusKey) {
      return;
    }
    focused.current = focusKey;
    const origin = frameOrigin(scroller, frame);
    const { box } = focus;
    // The middle of the box in the view. A box bigger than the view starts at its top and left
    // edge instead, so the beginning is what is seen.
    const left = origin.left + box.x0 * frame.offsetWidth;
    const top = origin.top + box.y0 * frame.offsetHeight;
    const width = (box.x1 - box.x0) * frame.offsetWidth;
    const height = (box.y1 - box.y0) * frame.offsetHeight;
    const margin = 16;
    scroller.scrollLeft =
      width + 2 * margin > scroller.clientWidth
        ? left - margin
        : left + width / 2 - scroller.clientWidth / 2;
    scroller.scrollTop =
      height + 2 * margin > scroller.clientHeight
        ? top - margin
        : top + height / 2 - scroller.clientHeight / 2;
  }, [focus, focusKey, cssWidth, sized]);

  // Dragging pans. A drag that moved is not a click, so a box is not picked at its end.
  const drag = useRef<{ x: number; y: number; left: number; top: number; moved: boolean } | null>(
    null,
  );
  const swallowClick = useRef(false);
  const [panning, setPanning] = useState(false);
  const [renderError, setRenderError] = useState<string | null>(null);
  function onPointerDown(event: PointerEvent<HTMLDivElement>) {
    const scroller = scrollRef.current;
    if (event.button !== 0 || scroller === null) {
      return;
    }
    drag.current = {
      x: event.clientX,
      y: event.clientY,
      left: scroller.scrollLeft,
      top: scroller.scrollTop,
      moved: false,
    };
  }
  function onPointerMove(event: PointerEvent<HTMLDivElement>) {
    const scroller = scrollRef.current;
    const start = drag.current;
    if (start === null || scroller === null) {
      return;
    }
    const dx = event.clientX - start.x;
    const dy = event.clientY - start.y;
    if (!start.moved && Math.hypot(dx, dy) > 4) {
      start.moved = true;
      scroller.setPointerCapture(event.pointerId);
      setPanning(true);
    }
    if (start.moved) {
      scroller.scrollLeft = start.left - dx;
      scroller.scrollTop = start.top - dy;
    }
  }
  function endDrag() {
    if (drag.current?.moved) {
      swallowClick.current = true;
      setTimeout(() => {
        swallowClick.current = false;
      }, 0);
    }
    drag.current = null;
    setPanning(false);
  }
  function onClickCapture(event: MouseEvent<HTMLDivElement>) {
    if (swallowClick.current) {
      event.stopPropagation();
      event.preventDefault();
      return;
    }
    const hit = event.target instanceof Element && event.target.closest(".insp-hit, .insp-pick");
    if (!hit) {
      onClear?.();
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.target instanceof HTMLInputElement) {
      return;
    }
    if (event.key === "+" || event.key === "=") zoomBy(1.25);
    else if (event.key === "-") zoomBy(0.8);
    else if (event.key === "0") changeZoom({ mode: "width" });
    else if (event.key === "9") changeZoom({ mode: "page" });
    else if (event.key === "[") onPage(Math.max(1, page - 1));
    else if (event.key === "]") onPage(Math.min(pageCount, page + 1));
    else return;
    event.preventDefault();
  }

  return (
    <div className="insp-viewer">
      <div className="insp-toolbar" role="toolbar" aria-label="PDF controls">
        <div className="insp-toolbar-group" data-group="pages">
          <button
            type="button"
            aria-label="Previous page"
            title="Previous page ([)"
            disabled={page <= 1}
            onClick={() => onPage(page - 1)}
          >
            ‹
          </button>
          <PageField page={page} pageCount={pageCount} onPage={onPage} />
          <button
            type="button"
            aria-label="Next page"
            title="Next page (])"
            disabled={page >= pageCount}
            onClick={() => onPage(page + 1)}
          >
            ›
          </button>
        </div>
        <div className="insp-toolbar-group" data-group="zoom">
          <button
            type="button"
            aria-label="Zoom out"
            title="Zoom out (-)"
            onClick={() => zoomBy(0.8)}
          >
            −
          </button>
          <output className="insp-zoom" aria-label="Zoom">
            {Math.round(effectiveScale * 100)}%
          </output>
          <button
            type="button"
            aria-label="Zoom in"
            title="Zoom in (+)"
            onClick={() => zoomBy(1.25)}
          >
            +
          </button>
          <button
            type="button"
            className="insp-actual-wide"
            aria-pressed={zoom.mode === "scale" && Math.abs(zoom.scale - 1) < 0.01}
            title="Actual size"
            onClick={() => changeZoom({ mode: "scale", scale: 1 })}
          >
            Actual size
          </button>
        </div>
        <div className="insp-toolbar-group" data-group="fit">
          <button
            type="button"
            className="insp-actual-narrow"
            aria-pressed={zoom.mode === "scale" && Math.abs(zoom.scale - 1) < 0.01}
            title="Actual size"
            onClick={() => changeZoom({ mode: "scale", scale: 1 })}
          >
            Actual size
          </button>
          <button
            type="button"
            aria-pressed={zoom.mode === "width"}
            title="Fit the page width (0)"
            onClick={() => changeZoom({ mode: "width" })}
          >
            Fit width
          </button>
          <button
            type="button"
            aria-pressed={zoom.mode === "page"}
            title="Fit the whole page (9)"
            onClick={() => changeZoom({ mode: "page" })}
          >
            Fit page
          </button>
        </div>
        {toolbar}
      </div>
      {/* biome-ignore lint/a11y/noStaticElementInteractions: the page is dragged from this region */}
      {/* biome-ignore lint/a11y/useAriaPropsSupportedByRole: the region is named for screen readers */}
      <div
        ref={scrollRef}
        className={panning ? "insp-scroll insp-panning" : "insp-scroll"}
        // biome-ignore lint/a11y/noNoninteractiveTabindex: a scroll region needs the keyboard
        tabIndex={0}
        aria-label={`Page ${page} of the PDF. Plus and minus zoom. Square brackets change the page.`}
        onKeyDown={onKeyDown}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onClickCapture={onClickCapture}
      >
        <div
          ref={frameRef}
          className="insp-page-frame"
          style={
            size === null ? undefined : { width: cssWidth, aspectRatio: `${size.w} / ${size.h}` }
          }
        >
          <canvas ref={canvasRef} role="img" aria-label={`Page ${page} of the PDF`} />
          {renderError !== null && (
            <p role="alert" className="insp-render-error">
              {renderError}
            </p>
          )}
          {children}
        </div>
      </div>
    </div>
  );
}
