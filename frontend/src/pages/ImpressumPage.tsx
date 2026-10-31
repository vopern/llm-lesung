import { hasImpressum, useOperator } from "../operator";
import { useTitle } from "../title";

// German in both UI languages: the legal label and wording.
export function ImpressumPage() {
  const operator = useOperator();
  useTitle("Impressum");
  if (operator === undefined) return null;
  if (!hasImpressum(operator)) {
    return (
      <article className="about-page prose">
        <h1>Impressum</h1>
        <p>Für diese Installation sind keine Angaben zum Betreiber hinterlegt.</p>
      </article>
    );
  }

  return (
    <article className="about-page prose">
      <h1>Impressum</h1>
      <p>Angaben gemäß § 18 Abs. 1 MStV:</p>
      <p>
        {operator.name}
        {operator.address.map((line) => (
          <span key={line}>
            <br />
            {line}
          </span>
        ))}
      </p>
      {operator.email && (
        <p>
          E-Mail: <a href={`mailto:${operator.email}`}>{operator.email}</a>
        </p>
      )}
    </article>
  );
}
