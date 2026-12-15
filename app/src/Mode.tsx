import type { AgentStatus, Connection } from "./api";
import { isTestSource, SOURCE } from "./api";

/** 실제 연결인지 테스트(데모)인지 한눈에 (#29). 하나라도 테스트면 "일부 테스트" */
export function ModeTag({ agent }: { agent: AgentStatus }) {
  const conns = agent.connections || [];
  const fake = conns.filter((c) => !c.real);
  const kind = fake.length === 0 ? "real" : fake.length === conns.length ? "test" : "mixed";
  const text = kind === "real" ? "실제 연결" : kind === "test" ? "테스트 · 데모" : "일부 테스트";
  return <div className={`mode mode-${kind}`} title={fake.map((c) => `${c.area}: ${c.label}`).join("\n")}>{text}</div>;
}

/** 실제 · 테스트 꼬리표 */
export function RealTag({ real, children }: { real: boolean; children?: React.ReactNode }) {
  return <span className={`rt ${real ? "rt-real" : "rt-test"}`}>{children ?? (real ? "실제" : "테스트")}</span>;
}

/** 공고 출처 꼬리표: 실제 사이트는 이름만, 테스트 출처는 노란 "테스트" */
export function SourceTag({ id }: { id?: string | null }) {
  if (!id) return null;
  const test = isTestSource(id);
  return <span className={`rt ${test ? "rt-test" : "rt-src"}`}>{SOURCE[id] || (test ? `테스트 · ${id}` : id)}</span>;
}

export function ConnectionRows({ conns }: { conns: Connection[] }) {
  return (
    <table className="docs conns">
      <thead><tr><th>기능</th><th>연결된 곳</th><th></th></tr></thead>
      <tbody>
        {conns.map((c) => (
          <tr key={c.area + c.key}>
            <td>{c.area}</td>
            <td>{c.label}</td>
            <td><RealTag real={c.real} /></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
