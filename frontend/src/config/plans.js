import { useEffect, useState } from "react";
import serverPlans from "../../../backend/services/payment/plans.config.json";
import API from "../services/api";

export const DEFAULT_PLANS = serverPlans;

export function formatInr(paise) {
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: paise % 100 === 0 ? 0 : 2,
  }).format((paise || 0) / 100);
}

export function usePlans() {
  const [plans, setPlans] = useState(DEFAULT_PLANS);

  useEffect(() => {
    let active = true;
    API.get("/api/payments/plans")
      .then(({ data }) => {
        if (active && data?.plans?.monthly && data?.plans?.yearly) {
          setPlans(data.plans);
        }
      })
      .catch(() => {
        // Keep bundled plans.config.json fallback
      });
    return () => {
      active = false;
    };
  }, []);

  return plans;
}
