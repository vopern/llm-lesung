import { useEffect, useState } from "react";
import { fetchOperator, type Operator } from "./api";

// The operator details are server data: undefined until loaded, null when none are set.
export function useOperator(): Operator | null | undefined {
  const [operator, setOperator] = useState<Operator | null | undefined>(undefined);
  useEffect(() => {
    let cancelled = false;
    fetchOperator()
      .then((o) => {
        if (!cancelled) setOperator(o);
      })
      .catch(() => {
        if (!cancelled) setOperator(null);
      });
    return () => {
      cancelled = true;
    };
  }, []);
  return operator;
}

export function hasImpressum(operator: Operator | null | undefined): operator is Operator {
  return !!operator?.name && operator.address.length > 0;
}
