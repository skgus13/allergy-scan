import React from "react";
import BoundingBoxOverlay from "./BoundingBoxOverlay";

export default function ResultCard({ result, previewUrl }) {
  if (!result) return null;

  return (
    <section className={`card verdict-${result.verdict.toLowerCase()}`}>
      <h2>
        판정 결과: <span className="badge">{result.verdict}</span> (신뢰도:{" "}
        {Math.round(result.confidence * 100)}%)
      </h2>
      <p className="disclaimer">
        ⚠️ 본 결과는 참고용이며, 최종 판단은 반드시 포장지 원문을 확인하세요.
      </p>

      <BoundingBoxOverlay
        previewUrl={previewUrl}
        imageWidth={result.imageWidth}
        imageHeight={result.imageHeight}
        detected={result.detected}
      />

      <h3>감지된 알레르기 성분 ({result.detected.length}건)</h3>
      <ul className="detected-list">
        {result.detected.map((d, idx) => (
          <li key={idx} className={d.userAllergic ? "danger-item" : ""}>
            <strong>{d.allergen}</strong> (매칭: &ldquo;{d.matchedText}&rdquo;, 출처: {d.source})
            {d.userAllergic && <span className="tag-danger">내 알레르기 위험!</span>}
          </li>
        ))}
      </ul>

      {result.cautionNotices?.length > 0 && (
        <div className="caution-box">
          <strong>교차 오염 안내 문구:</strong>
          <ul>
            {result.cautionNotices.map((n, i) => (
              <li key={i}>{n}</li>
            ))}
          </ul>
        </div>
      )}

      <details>
        <summary>추출된 OCR 원문 보기</summary>
        <pre className="ocr-pre">{result.ocrText}</pre>
      </details>
    </section>
  );
}
