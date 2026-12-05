import React from "react";

export default function BoundingBoxOverlay({
  previewUrl,
  imageWidth,
  imageHeight,
  detected = [],
}) {
  if (!previewUrl) return null;

  return (
    <div className="image-stage">
      <img src={previewUrl} alt="업로드된 성분표" className="preview-img" />
      {/* TODO [팀원 3]: imageWidth/imageHeight 대비 비율로 detected[].bbox 오버레이 렌더링 고도화 */}
    </div>
  );
}
