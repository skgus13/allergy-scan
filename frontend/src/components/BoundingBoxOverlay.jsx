import React, { useState } from "react";

export default function BoundingBoxOverlay({
  previewUrl,
  imageWidth = 0,
  imageHeight = 0,
  detected = [],
}) {
  const [naturalSize, setNaturalSize] = useState({ width: 0, height: 0 });

  if (!previewUrl) return null;

  const baseWidth = imageWidth > 0 ? imageWidth : naturalSize.width;
  const baseHeight = imageHeight > 0 ? imageHeight : naturalSize.height;

  const validBoxes =
    baseWidth > 0 && baseHeight > 0
      ? detected
          .map((item, index) => {
            if (!Array.isArray(item.bbox) || item.bbox.length < 4) return null;
            const [rawX1, rawY1, rawX2, rawY2] = item.bbox.map(Number);
            if ([rawX1, rawY1, rawX2, rawY2].some((v) => Number.isNaN(v))) {
              return null;
            }

            const x1 = Math.max(0, Math.min(rawX1, baseWidth));
            const y1 = Math.max(0, Math.min(rawY1, baseHeight));
            const x2 = Math.max(x1, Math.min(rawX2, baseWidth));
            const y2 = Math.max(y1, Math.min(rawY2, baseHeight));

            const widthPct = ((x2 - x1) / baseWidth) * 100;
            const heightPct = ((y2 - y1) / baseHeight) * 100;
            if (widthPct <= 0 || heightPct <= 0) return null;

            return {
              key: `${item.allergen}-${index}`,
              allergen: item.allergen,
              matchedText: item.matchedText,
              userAllergic: Boolean(item.userAllergic),
              style: {
                left: `${(x1 / baseWidth) * 100}%`,
                top: `${(y1 / baseHeight) * 100}%`,
                width: `${widthPct}%`,
                height: `${heightPct}%`,
              },
            };
          })
          .filter(Boolean)
      : [];

  const handleImageLoad = (e) => {
    setNaturalSize({
      width: e.currentTarget.naturalWidth,
      height: e.currentTarget.naturalHeight,
    });
  };

  return (
    <div className="image-stage">
      <div className="bbox-wrapper">
        <img
          src={previewUrl}
          alt="업로드된 성분표"
          className="preview-img"
          onLoad={handleImageLoad}
        />
        <div className="bbox-layer" aria-label="감지된 알레르기 위치 표시">
          {validBoxes.map((box) => (
            <div
              key={box.key}
              className={`bbox-rect ${
                box.userAllergic ? "bbox-rect-danger" : "bbox-rect-info"
              }`}
              style={box.style}
              title={`${box.allergen} (${box.matchedText})`}
            >
              <span
                className={`bbox-label ${
                  box.userAllergic ? "bbox-label-danger" : "bbox-label-info"
                }`}
              >
                {box.allergen}
              </span>
            </div>
          ))}
        </div>
      </div>

      {validBoxes.length > 0 && (
        <div className="bbox-legend">
          <span className="bbox-legend-item">
            <i className="bbox-swatch bbox-swatch-danger" />내 알레르기 위험
          </span>
          <span className="bbox-legend-item">
            <i className="bbox-swatch bbox-swatch-info" />기타 감지 성분
          </span>
        </div>
      )}
    </div>
  );
}
