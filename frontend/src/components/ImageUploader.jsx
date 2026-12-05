import React from "react";

export default function ImageUploader({
  loading,
  errorMsg,
  onFileChange,
  onSubmit,
}) {
  return (
    <section className="card">
      <h2>성분표 사진 촬영 또는 업로드</h2>
      <form onSubmit={onSubmit} className="upload-form">
        <input
          type="file"
          accept="image/*"
          capture="environment"
          onChange={onFileChange}
        />
        <button type="submit" className="btn-primary" disabled={loading}>
          {loading ? "OCR 및 알레르기 분석 중..." : "성분표 분석 시작"}
        </button>
      </form>
      {errorMsg && <p className="error-text">{errorMsg}</p>}
    </section>
  );
}
