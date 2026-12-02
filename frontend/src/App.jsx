import React, { useEffect, useState } from "react";
import {
  analyzeImage,
  fetchMyAllergens,
  fetchScanHistory,
  fetchSupportedAllergens,
  saveMyAllergens,
} from "./api/client";
import HomePage from "./pages/HomePage";
import ScanPage from "./pages/ScanPage";
import ResultPage from "./pages/ResultPage";
import HistoryPage from "./pages/HistoryPage";
import "./App.css";

const DEFAULT_19_ALLERGENS = [
  "알류(가금류)", "우유", "메밀", "땅콩", "대두", "밀", "고등어", "게", "새우",
  "돼지고기", "복숭아", "토마토", "아황산류", "호두", "닭고기", "쇠고기", "오징어", "조개류", "잣",
];

export default function App() {
  const [allergenList, setAllergenList] = useState(DEFAULT_19_ALLERGENS);
  const [selectedAllergens, setSelectedAllergens] = useState(["우유", "땅콩"]);
  const [imageFile, setImageFile] = useState(null);
  const [previewUrl, setPreviewUrl] = useState("");
  const [barcode, setBarcode] = useState("");
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState(null);
  const [history, setHistory] = useState([]);
  const [errorMsg, setErrorMsg] = useState("");

  useEffect(() => {
    fetchSupportedAllergens()
      .then((data) => {
        if (data?.allergens) setAllergenList(Object.keys(data.allergens));
      })
      .catch(() => {});

    fetchMyAllergens()
      .then((data) => {
        if (data?.allergens?.length) setSelectedAllergens(data.allergens);
      })
      .catch(() => {});

    fetchScanHistory()
      .then((data) => setHistory(data?.items || []))
      .catch(() => {});
  }, []);

  const toggleAllergen = (item) => {
    setSelectedAllergens((prev) =>
      prev.includes(item) ? prev.filter((a) => a !== item) : [...prev, item]
    );
  };

  const handleSaveAllergens = async () => {
    try {
      await saveMyAllergens(selectedAllergens);
      alert("내 알레르기 설정이 저장되었습니다.");
    } catch (e) {
      alert(e.message);
    }
  };

  const handleFileChange = (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setImageFile(file);
    setPreviewUrl(URL.createObjectURL(file));
    setResult(null);
    setErrorMsg("");
  };

  const handleAnalyze = async (e) => {
    e.preventDefault();
    if (!imageFile) {
      setErrorMsg("성분표 사진을 먼저 선택하거나 촬영해 주세요.");
      return;
    }
    setLoading(true);
    setErrorMsg("");
    try {
      const res = await analyzeImage({
        imageFile,
        barcode: barcode.trim() || undefined,
        userAllergens: selectedAllergens,
      });
      setResult(res);
      const hist = await fetchScanHistory();
      setHistory(hist?.items || []);
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="container">
      <header className="header">
        <h1>AllergyScan</h1>
        <p>식품 성분표 알레르기 자동 판별 앱 서비스</p>
      </header>

      <HomePage
        allergenList={allergenList}
        selectedAllergens={selectedAllergens}
        onToggleAllergen={toggleAllergen}
        onSaveAllergens={handleSaveAllergens}
      />

      <ScanPage
        barcode={barcode}
        loading={loading}
        errorMsg={errorMsg}
        onFileChange={handleFileChange}
        onBarcodeChange={setBarcode}
        onAnalyze={handleAnalyze}
      />

      <ResultPage result={result} previewUrl={previewUrl} />

      <HistoryPage history={history} />
    </div>
  );
}
