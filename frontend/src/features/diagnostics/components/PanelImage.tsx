import { useState } from 'react';

import { Button } from '@/components/ui/button';
import type { PanelOut } from '@/features/diagnostics/types';

interface Props {
  src: string;
  alt: string;
  panel?: PanelOut;
  width: number | null;
  loading?: 'lazy' | 'eager';
}

/** One panel of a composite image scaled to the cell, or the whole image. */
export const PanelImage = ({ src, alt, panel, width, loading = 'lazy' }: Props) => {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  if (failedSrc === src)
    return (
      <div
        role="status"
        className="flex min-h-48 flex-col items-center justify-center gap-2 p-4 text-center text-sm text-muted-foreground"
      >
        <p>Published image unavailable: {alt}</p>
        <Button variant="outline" size="sm" onClick={() => setFailedSrc(null)}>
          Retry image
        </Button>
        <a
          href={src}
          target="_blank"
          rel="noreferrer"
          className="rounded text-blue-600 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          Open original image
        </a>
      </div>
    );
  if (!panel || !width) {
    return (
      <img
        src={src}
        alt={alt}
        loading={loading}
        onError={() => setFailedSrc(src)}
        className="block h-auto w-full"
      />
    );
  }
  return (
    <div
      className="relative w-full overflow-hidden"
      style={{ aspectRatio: `${panel.width} / ${panel.height}` }}
    >
      <img
        src={src}
        alt={alt}
        loading={loading}
        onError={() => setFailedSrc(src)}
        className="absolute max-w-none"
        style={{
          width: `${(width / panel.width) * 100}%`,
          left: `${(-panel.left / panel.width) * 100}%`,
          top: `${(-panel.top / panel.height) * 100}%`,
        }}
      />
    </div>
  );
};
