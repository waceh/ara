<!-- Korean synthetic requirements for 72 SWE-bench Multilingual items. See README.md. [[CODE:n]] = n-th fenced code block of the original issue. -->

### axios__axios-4731
`follow-redirects` 때문에 예상하지 못한 기본 `maxBodyLength` 제한이 적용됨
현상: `follow-redirects` 버전을 올린 뒤부터 요청 본문 크기에 기본 10MB 제한이 걸리기 시작했습니다. 이전에는 요청 데이터 크기 제한이 없었습니다.
문제점
1. 기본 제한값이 axios 문서에 안내되어 있지 않음
2. 기본값 변경이 변경 이력에 호환성 깨짐으로 기재되지 않음
3. `maxRedirects = 0` 이면 기본값이 무제한이 됨
재현
[[CODE:1]]
기대 결과: `maxRedirects` 값과 관계없이 기본 `maxBodyLength`가 일관되게 동작하고 문서화되어야 합니다.
환경: Axios 0.24.0, HTTP 어댑터, Node.js 16.13.0

### axios__axios-4738
Node.js 환경에서 설정의 `timeoutErrorMessage`가 동작하지 않음
0.26.1 → 0.27.2 업그레이드 후 Node.js에서 설정한 사용자 지정 타임아웃 오류 메시지가 적용되지 않고 "timeout of *ms exceeded"가 그대로 나옵니다. 예전 이슈 #3580과 같은 문제입니다.
재현
[[CODE:1]]
기대: 사용자 지정 타임아웃 오류 메시지
실제: timeout of 5000ms exceeded
환경: Axios 0.27.2, nock 어댑터, Node.js 16.13.1

### axios__axios-5085
AxiosHeaders에서 'set-cookie'를 조회하면 배열이 아니라 문자열이 반환됨
0.27.2 이하 버전에서는 `response.headers['set-cookie']`를 읽으면 쿠키 배열이 나왔습니다.
[[CODE:1]]
1.x 버전부터는 `response.headers.get('set-cookie')`가 문자열을 반환합니다.
[[CODE:2]]
그래서 받은 set-cookie 값을 다른 응답에 붙일 때 문제가 생깁니다.
재현
[[CODE:3]]
기대 결과: `AxiosHeaders.get('set-cookie')`가 쿠키 배열을 반환해야 합니다.
환경: Axios 1.1.2, Node.js 16.17.0

### axios__axios-5316
Node.js 18 전역 FormData 타입을 쓰면 오류 발생
요청 데이터로 Node.js 18의 FormData 인스턴스를 넘기면 아래 오류가 납니다.
[[CODE:1]]
http 어댑터(lib/adapters/http.js)에서 데이터 타입을 검사하는 부분에서 나는 것 같습니다. 현재 검사는 브라우저나 node-fetch 패키지의 FormData만 예상하고 Node.js 18에 추가된 FormData는 고려하지 않는 것으로 보입니다.
재현
[[CODE:2]]
기대 결과: Node.js 기본 FormData 지원
환경: Axios 1.2.0, Node.js v18.12.1

### axios__axios-5892
응답 헤더 content-encoding 값이 소문자로 자동 변환되지 않음
여러 서비스가 content-encoding 헤더 값을 'Gzip', 'GZIP', 'GZip'처럼 대소문자를 섞어 보냅니다. storage.googleapis.com에서 다운로드할 때 응답 헤더 content-encoding 값이 'GZIP'이라 axios가 압축 해제를 하지 않습니다. 헤더 값은 대소문자를 구분하지 않고 처리해야 한다고 생각합니다.
재현: content-encoding 헤더가 소문자가 아닌 압축 응답을 받는 모든 요청
환경: Axios 1.5.0, http 어댑터, Node.js 18

### axios__axios-6539
서버 측 요청 위조(SSRF) 취약점 (CVE-2024-39338)
경로 기준 상대 URL 요청이 프로토콜 상대 URL로 처리되는 동작 때문에 SSRF 공격이 가능합니다. 공격자가 서버에서 임의 요청을 보내 내부 시스템에 접근하거나 민감한 데이터를 빼낼 수 있습니다.
재현: 개발자는 기준 URL(base URL)에 대한 상대 경로를 호출하려 했지만, 공격자가 만든 프로토콜 상대 URL(//로 시작)이 그대로 서버에서 요청됩니다. 서버 측에서는 기준이 될 프로토콜이 없으므로 오류가 나야 정상인데 유효한 URL이 만들어져 요청됩니다.
취약한 코드 예
[[CODE:1]]
1.3.2 이전 기대 출력
[[CODE:2]]
개발자가 기대했을 수 있는 출력
[[CODE:3]]
실제 출력
[[CODE:4]]
1.3.2 이전에는 서버 측 요청용 URL을 파싱할 때 Node.js URL 클래스에 인자를 하나만 넘겼습니다.
[[CODE:5]]
1.3.2부터 상대 경로의 기준 URL로 `http://localhost`를 쓰도록 바뀌었습니다.
[[CODE:6]]
프로토콜 상대 URL은 절대 URL로 간주되어 config.baseURL 값이 무시됩니다.

### briannesbitt__carbon-2665
floorYear()가 동작하지 않음
아래 코드에서 문제가 발생합니다.
[[CODE:1]]
Carbon 2.61.0, PHP 7.4.3

### briannesbitt__carbon-2752
`->is()` 메서드 버그: 10월 날짜에 1월인지 물어보면 true를 반환함
[[CODE:1]]
Carbon 2.65.0, PHP 8.1.13
기대 결과
[[CODE:2]]
실제 결과
[[CODE:3]]

### briannesbitt__carbon-2762
반올림하면 사용자 지정 cascade factor가 깨짐
사용자 지정 cascade factor와 반올림(round)을 같이 쓰면 동작하지 않습니다. 가장 큰 단위를 시간으로 두고 싶은데, 반올림이 없으면 정상이고 반올림을 넣으면 사용자 지정 cascade factor가 무시되어 24시간을 넘는 시간 값이 나오지 않습니다(내부적으로 일 단위로 바뀜). 그 뒤에 totalHours로 다시 시간으로 바꾸려 해도 안 됩니다. 분 단위 반올림이 시간 값에 영향을 주면 안 됩니다.
[[CODE:1]]
Carbon 2.64.0, PHP 8.1.13
기대 결과
[[CODE:2]]
실제 결과
[[CODE:3]]

### briannesbitt__carbon-2813
`Psr\Clock\ClockInterface` 구현
`Psr\Clock\ClockInterface`를 요구하는 곳에 `Carbon\FactoryImmutable`을 쓸 수 있게 해 주세요.

### briannesbitt__carbon-2981
v3에서 CarbonInterval에 간격을 더한 뒤 totalSeconds가 틀림
[[CODE:1]]
간격(interval)에 다른 간격을 더하면 사람이 읽는 표현은 맞게 나오는데 totalSeconds 계산에는 반영되지 않습니다. Carbon v2에서는 잘 동작했습니다.
Carbon 3.1.1, PHP 8.3
기대 결과
[[CODE:2]]
실제 결과
[[CODE:3]]

### briannesbitt__carbon-3005
"Serialization of 'Closure' is not allowed" 오류
CarbonInterval을 직렬화하는 것은 문제가 없습니다.
[[CODE:1]]
그런데 diffAsCarbonInterval로 만든 CarbonInterval을 직렬화하면 "Serialization of 'Closure' is not allowed" 오류가 납니다.
[[CODE:2]]
Laravel에서 Carbon 2로 저장해 둔 CarbonInterval을 역직렬화할 때도 문제가 있어서 아래처럼 해야 합니다.
[[CODE:3]]
Carbon 3.3.0, PHP 8.3.4
기대 결과
[[CODE:4]]
실제 결과
[[CODE:5]]
Carbon 3에서 실패하고 Carbon 2에서는 잘 됩니다.

### briannesbitt__carbon-3041
CarbonPeriod에서 날짜(day)를 꺼내면 타임존이 사라짐
[[CODE:1]]
Carbon 3.3.1, PHP 8.2
기대 결과
[[CODE:2]]
실제 결과
[[CODE:3]]
Carbon v2에서는 같은 코드가 `Australia/Melbourne`을 반환했습니다. PHP `DatePeriod`를 상속하도록 바뀐 뒤 의도된 동작인지 모르겠지만, 그렇다면 업그레이드 가이드에 안내가 필요해 보입니다.

### briannesbitt__carbon-3073
간격이 absolute일 때 CarbonInterval `lte` 결과가 틀림
[[CODE:1]]
Carbon 3.8.0, PHP 8.3.11
기대 결과
[[CODE:2]]
실제 결과
[[CODE:3]]
`lte()`가 간격의 `absolute` 부분을 무시하는 것 같습니다.

### briannesbitt__carbon-3098
CarbonInterval::make()에서 정밀도가 높은 초 값을 파싱하면 DateMalformedIntervalStringException 발생
[[CODE:1]]
Carbon 3.8.0, PHP 8.1.3
기대 결과
[[CODE:2]]
실제 결과
[[CODE:3]]
오류 위치를 좁혀 보니 CarbonInterval.php의 아래 부분입니다.
[[CODE:4]]
실수(float)를 다루면서 결과를 반올림하지 않아서 10진수/2진수 변환(IEEE 754) 때문에 이상한 값이 생깁니다.

### briannesbitt__carbon-3103
immutable Carbon 인스턴스에서 setUnitNoOverflow 결과가 틀림
[[CODE:1]]
Carbon 3.8.1, PHP 8.3
기대 결과
[[CODE:2]]
실제 결과
[[CODE:3]]
최근 커밋 335aa70의 변경 때문인 것 같습니다. 테스트를 보니 `setUnitNoOverflow`는 mutable 인스턴스로만 테스트되고 있습니다.

### gin-gonic__gin-1805
StaticFS 사용 시 404 응답에 기본 엔진이 로그를 두 줄 남김
기본 엔진을 써도 404가 나면 로그가 두 줄 찍힙니다. `router.StaticFS`를 빼면 문제가 사라집니다.
코드 예
[[CODE:1]]
환경: go 1.11.4, gin master, OSX 10.13.6

### gin-gonic__gin-1957
HTTP 헤더 값 바인딩 지원 요청
서비스를 리팩터링하다 보니 gin에는 HTTP 헤더를 구조체에 바인딩하는 기능이 없습니다. 이 기능이 있으면 좋겠습니다.
[[CODE:1]]

### gin-gonic__gin-2121
extraHeaders를 nil로 넘기면 DataFromReader가 죽음
추가 헤더를 지정하지 않으면 `gin.Context.DataFromReader`에서 패닉이 납니다. 매번 `map[string]string{}`를 넘기지 않아도 되도록 API를 유지한 채 아래처럼 고치면 좋겠습니다.
[[CODE:1]]
그리고 render/reader.go에서 추가 헤더가 전역 헤더를 덮어쓰지 않는 이유도 궁금합니다.
[[CODE:2]]
재현
[[CODE:3]]
기대 결과: 정상 응답
[[CODE:4]]
실제 결과: 패닉 복구 후 500 응답
[[CODE:5]]
환경: go1.13 linux/amd64, gin v1.4.0 및 master, ubuntu

### gin-gonic__gin-2755
gin.CreateTestContext로 만든 컨텍스트를 engine.HandleContext에 넘기면 params가 없을 때 패닉 발생
파라미터가 파싱되지 않은 컨텍스트로 router.HandleContext를 호출하면 tree.go:446에서 패닉이 납니다.
재현
[[CODE:1]]
기대 결과
[[CODE:2]]
실제 결과
[[CODE:3]]
환경: go 1.16.3, gin 1.7.1, macosx

### gin-gonic__gin-3227
RedirectFixedPath가 끝 슬래시까지 리다이렉트함
RedirectTrailingSlash 설정과 관계없이 RedirectFixedPath가 끝 슬래시(trailing slash)를 리다이렉트합니다.
gin.go 주석에는 RedirectTrailingSlash가 독립적이라고 되어 있는데, RedirectFixedPath를 쓰면 끝 슬래시도 항상 리다이렉트된다는 말은 없습니다. 의도된 동작이라면 주석을 보완해야 하고, 아니라면 gin.go에서 trailingSlash 인자로 engine.RedirectFixedPath를 넘기는 부분이 문제입니다. RedirectFixedPath를 쓰는 경우 항상 true가 됩니다.
재현
[[CODE:1]]
기대 결과
[[CODE:2]]
실제 결과
[[CODE:3]]
환경: go1.13.8 darwin/amd64, gin v1.5.0

### gin-gonic__gin-3741
상태 코드 200 미만 응답의 로그 색상은 흰색이어야 하지 않나요?
로거가 상태 코드 200 미만 응답을 빨간색으로 출력합니다(logger.go). 200 미만 HTTP 상태 코드는 오류가 아니라 정보성 응답이므로 흰색이 더 맞아 보입니다. 웹소켓 프로토콜 전환(101)에서 발견했습니다.

### gin-gonic__gin-3820
필수가 아닌 파일 파라미터를 바인딩하면 바로 오류가 남
필수가 아닌(optional) 파일 파라미터를 바인딩하면 오류가 반환됩니다.
재현
[[CODE:1]]
기대 결과
[[CODE:2]]
실제 결과
[[CODE:3]]
환경: go1.20.4 darwin/arm64, gin 53fbf4d, macOS

### gin-gonic__gin-4003
HandleMethodNotAllowed=true이고 핸들러가 하나도 없으면 "makeslice: cap out of range" 런타임 오류
`HandleMethodNotAllowed`를 `true`로 두고 등록된 핸들러가 없으면 서버가 `runtime error: makeslice: cap out of range` 패닉을 냅니다.
재현
[[CODE:1]]
기대 결과: 죽지 않고 404 같은 HTTP 오류 응답
실제 결과
[[CODE:2]]
환경: go 1.22.4, gin 1.10.0, MacOS

### google__gson-1014
JsonTreeReader로 값을 건너뛸 때 버그
`JsonReader`로 JSON 객체를 읽을 때는 `skipValue()`가 구조를 잘 건너뜁니다.
[[CODE:1]]
그런데 `JsonTreeReader`로 읽으면 `skipValue()`에서 `ArrayIndexOutOfBoundsException`이 납니다.
[[CODE:2]]
스택 트레이스
[[CODE:3]]
261번째 줄에서 `stackSize`가 `1`인 상태로 `popStack()`을 호출해 `stackSize`가 `0`이 되고, 262번째 줄 호출에서 `ArrayIndexOutOfBoundsException`이 발생합니다.

### google__gson-1093
JsonWriter#value(java.lang.Number)는 lenient 모드를 지원하는데 JsonWriter#value(double)은 지원하지 않음
lenient 모드에서 JsonWriter#value(java.lang.Number)는 `NaN`, `Infinity`, `-Infinity` 같은 유사 숫자 값을 쓸 수 있습니다.
[[CODE:1]]
그런데 JsonWriter#value(double)은 다르게 동작합니다.
[[CODE:2]]
그래서 스트리밍으로 쓸 때 double을 박싱하지 않고는(`out.value((Number) Double.valueOf(Double.NaN))`) 이런 값을 쓸 수 없습니다. 박싱은 성능이 나쁘므로 지원되면 좋겠습니다.

### google__gson-1100
GsonBuilder().setDateFormat("yyyy-MM-dd")로 만든 Gson의 toJson 호출 시 예외 발생 (2.8.1)
날짜 필드 값이 null인 객체를 `setDateFormat("yyyy-MM-dd")`를 지정한 Gson으로 직렬화하면 예외가 납니다.
코드
//data class
class Person{
  private Date age;
  //getter setter
}
//demo
Gson gson = new GsonBuilder().setDateFormat("yyyy-MM-dd").create();
Person p = new Person(); //age is null
System.out.println(gson.toJson(p));
예외
Exception in thread "main" java.lang.NullPointerException
	at java.util.Calendar.setTime(Calendar.java:1770)
	at java.text.SimpleDateFormat.format(SimpleDateFormat.java:943)
	at java.text.SimpleDateFormat.format(SimpleDateFormat.java:936)
	at java.text.DateFormat.format(DateFormat.java:345)
	at com.google.gson.DefaultDateTypeAdapter.write(DefaultDateTypeAdapter.java:88)
	at com.google.gson.DefaultDateTypeAdapter.write(DefaultDateTypeAdapter.java:40)
	at com.google.gson.internal.bind.TypeAdapterRuntimeTypeWrapper.write(TypeAdapterRuntimeTypeWrapper.java:69)
	at com.google.gson.internal.bind.ReflectiveTypeAdapterFactory$1.write(ReflectiveTypeAdapterFactory.java:125)
	at com.google.gson.internal.bind.ReflectiveTypeAdapterFactory$Adapter.write(ReflectiveTypeAdapterFactory.java:243)
	at com.google.gson.Gson.toJson(Gson.java:669)
	at com.google.gson.Gson.toJson(Gson.java:648)
	at com.google.gson.Gson.toJson(Gson.java:603)
	at com.google.gson.Gson.toJson(Gson.java:583)

### google__gson-2024
새 FieldNamingPolicy 추가 요청: UPPER_CASE_WITH_UNDERSCORES
연동하려는 서비스가 필드 이름에 UPPER_CASE_WITH_UNDERSCORES 명명 규칙을 씁니다.
[[CODE:1]]
현재 Gson은 기본으로 LOWER_CASE_WITH_UNDERSCORES만 지원해서 직접 FieldNamingStrategy 클래스를 구현하고 코드를 일부 복사해야 합니다.
[[CODE:2]]
Gson이 새 enum 값으로 직접 지원해 주면 좋겠습니다.

### google__gson-2061
문서 끝(END_DOCUMENT)에서 JsonReader.hasNext()가 true를 반환함
문서 끝에 도달했을 때(reader.peek() == JsonToken.END_DOCUMENT) JsonReader.hasNext()가 true를 반환합니다.

### google__gson-2134
ISO8061Utils.parse()가 존재하지 않는 날짜를 허용함
Gson 2.9.0
[[CODE:1]]
`ISO8061Utils.parse()`가 `2022-14-30`처럼 존재하지 않는 날짜를 너그럽게 처리해서 유효한 `Date` 객체를 만들어 버립니다.
아래 단위 테스트가 실패하고
[[CODE:2]]
만들어진 `Date`의 `toString()` 결과는 다음과 같습니다.
[[CODE:3]]
일(day) 값이 잘못된 경우도 마찬가지입니다.
[[CODE:4]]
[[CODE:5]]
기대 동작: 예외 발생(아마 `IllegalArgumentException`)
실제 동작: 잘못된 값의 초과분을 흡수한 유효한 `Date` 객체가 생성됨

### google__gson-2158
기본 타입 어댑터가 직렬화할 때 숫자 변환을 하지 않음
Gson 2.9.0, Java 17
기본 타입(primitive)용 내장 어댑터가 직렬화 시 숫자 변환을 하지 않습니다. 타입 안전하지 않은 `Gson.toJson(Object, Type)`을 쓰면 잘 드러납니다.
[[CODE:1]]
`byte` 어댑터가 쓰여야 하는데도 `1.5`가 출력됩니다. 기본 타입 어댑터가 `JsonWriter.value(Number)` 대신 기본 타입용 `JsonWriter.value` 메서드를 직접 호출하도록 리팩터링하다가 발견했습니다.
기대 동작: 축소/확장 변환을 하거나 예외 발생
실제 동작: 요청한 어댑터 타입과 맞지 않아도 `Number.toString()` 결과를 그대로 출력
재현
[[CODE:2]]

### google__gson-2311
BigInteger 값에서 JsonPrimitive#equals 메서드가 잘못 동작함
Gson 2.9.0, OpenJDK 17, Gradle 7.3.3
`BigInteger` 값을 가진 두 `JsonPrimitive`의 `Number#longValue` 값이 같으면 `equals`가 `true`를 반환합니다. 그래서 `23648748948963264236478263434`와 `808933803388026932016705674`가 같은 값으로 취급됩니다. 두 숫자 모두 `Long.MAX_VALUE`보다 커서 `longValue()`에서 하위 64비트만 비교되는데, 그 값이 둘 다 `6484271001536295050`입니다.
기대 동작: 실제로 다른 값이면 `JsonPrimitive#equals`가 `false`를 반환
실제 동작: 하위 64비트가 같은 `BigInteger`에 대해 `true` 반환
재현
[[CODE:1]]

### google__gson-2479
`Object`나 `JsonElement`용 어댑터를 등록하려 하면 `GsonBuilder`가 예외를 던지도록 개선
`GsonBuilder`로는 `Object`와 `JsonElement`(및 하위 클래스)의 내장 어댑터를 덮어쓸 수 없는데 사용자가 알기 어렵습니다(#1177 참고). 필드에 `@JsonAdapter`를 쓰면 덮어쓸 수 있습니다.
요청 사항
- `GsonBuilder.registerTypeAdapter`에 `Object`, `JsonElement` 또는 그 하위 클래스를 넘기면 예외 발생
- `GsonBuilder.registerTypeHierarchyAdapter`에 `JsonElement` 또는 그 하위 클래스를 넘기면 예외 발생
- 두 메서드 문서에 이 어댑터들은 덮어쓸 수 없다고(대신 `@JsonAdapter` 사용 가능) 명시
대안: 문서(문제 해결 가이드 포함)만 보완하거나, #1177 제안처럼 덮어쓰기를 허용

### jekyll__jekyll-8047
where_exp에서 연산자를 2개 넘게 쓰면 동작하지 않음
아래 코드는 정상 동작하는데
[[CODE:1]]
아래 코드는 오류가 납니다.
[[CODE:2]]
오류: `Liquid Exception: Liquid syntax error (line 4): Expected end_of_string but found id in /_layouts/archive.html`
환경: MacOS Catalina, jekyll 최신
기대 결과: where_exp에서 연산자를 2개 넘게(제한 없이) 쓸 수 있어야 함
현재: or 연산자를 최대 2개까지만 쓸 수 있음

### jekyll__jekyll-8167
slugify가 타밀어 모음 부호를 하이픈으로 바꿈
환경: OSX 10.15.2, jekyll 3.8.5, github-pages 203
유니코드 타밀어 파일 이름(`மல்லிப்பூ வகைகள்.md`)의 글을 만들었습니다. 생성되는 고유 링크(permalink)에 모든 글자와 결합 부호가 그대로 들어가고 공백만 하이픈으로 바뀌어 `மல்லிப்பூ-வகைகள்.html`이 될 것으로 기대했습니다.
실제로는 `மல-லிப-பூ-வகைகள.html`처럼 단어가 엉뚱한 곳에서 잘립니다.
lib/jekyll/utils.rb의 `replace_character_sequence_with_hyphen`이 정규식 `/[^[:alnum:]._~!$&'()+,;=@]+/`에 걸리는 문자를 `-`로 바꾸는데, `U+0BCD`처럼 `alnum`에 해당하지 않는 유니코드 글자/부호가 많습니다. 유니코드 범주를 써서 `/[^\p{M}\p{L}\p{Nd}._~!$&'()+,;=@]+/`로 바꾸는 것을 제안합니다.

### jekyll__jekyll-8761
글(post)에서 `{{ page.name }}`이 아무것도 반환하지 않음
환경: Debian 11, jekyll 최신
기대 결과: 문서 설명처럼 페이지와 마찬가지로 글에서도 `{{ page.name }}`이 파일 이름을 반환해야 합니다.
현재: 글에서는 아무것도 반환하지 않습니다.
재현
1. `jekyll new blog`
2. 기본 글 어딘가에 `{{ page.name }}` 추가
3. 기본 글 확인

### jekyll__jekyll-8771
증분 빌드가 데이터 파일 변경을 무시함
환경: MacOS 10.13.6, jekyll 4.0.0.pre.alpha1
기대 결과: `jekyll build --incremental`을 따로 여러 번 실행하면 사이트가 갱신되어야 합니다.
현재: `jekyll build --incremental`이 홈 페이지의 데이터 파일 변경을 전부 무시하고 매번 같은 페이지를 출력합니다. `jekyll serve -i -l`은 정상입니다.
재현: 데모 저장소에서 `yarn`, `yarn dev` 실행 후 `_data/amyspark.yml`의 날짜를 고치고 페이지가 갱신되는지 확인

### jekyll__jekyll-9141
같은 파일인데 두 파일이 충돌한다고 경고함
환경: Mac OS 12.6, ruby 3.0.0, jekyll 4.2.2
기대 결과: 같은 파일이면 `bundle exec jekyll serve` 실행 시 충돌 경고가 나오지 않아야 합니다.
[[CODE:1]]
현재
[[CODE:2]]
전체 경로 `/User/Xingheng/repos/_guides/filename.md`와 상대 경로 `_guides/filenname.md`를 서로 다른 파일로 보는 것 같습니다.
로그
[[CODE:3]]

### jqlang__jq-2235
-0 명령행 옵션 추가
raw 출력이 아닌 모드에서도 `xargs -0` 등과 함께 쓸 수 있게 줄바꿈(`LF`) 대신 ASCII `NUL`로 구분해서 출력하는 옵션이 있으면 좋겠습니다. raw 출력 모드에서는 `-j`와 `"\u0000"` 출력으로 가능하긴 합니다.
임시 방법: raw 출력 모드에서 문자열은 먼저 `tojson`으로 넘기기 `jq -rj '... | if type=="string" then tojson else . end'`

### jqlang__jq-2598
elif와 생략 가능한 else가 같이 동작하지 않음
`if`의 `else`는 생략할 수 있는데, `elif`가 하나 이상 있으면 생략이 안 되는 것 같습니다.
재현
[[CODE:1]]
기대 결과
[[CODE:2]]
`1,2,3 | if . == 1 then 1 elif . == 2 then 2 else . end`와 같은 결과여야 합니다.
환경: jq-1.6-159-gcff5336. gojq는 elif와 함께 else 생략을 지원합니다.

### jqlang__jq-2650
일반 객체 인덱스를 연달아 쓸 수 없음
하위 필드를 고를 때(`.foo.bar`) 일반 표기(`.["foo"].["bar"]`)를 쓰면 문법 오류가 납니다.
입력(sample.json)
[[CODE:1]]
.media-content.media:credits 값을 최상위로 꺼내고 필드 이름을 "credits"로 바꾸려고 합니다.
[[CODE:2]]
기대 출력
[[CODE:3]]
실제 출력
[[CODE:4]]
환경: macOS Ventura 13.1, jq 1.6
키가 식별자 형태면 동작합니다.
[[CODE:5]]
[[CODE:6]]
[[CODE:7]]
하지만 첫 번째 선택자 뒤에 따옴표 일반 표기를 이어 쓰면 여전히 안 됩니다.
[[CODE:8]]
파이프 연산자를 쓰는 우회 방법은 찾았습니다.
[[CODE:9]]
문서에 따르면 `.foo.bar`는 `.["foo"].["bar"]`와 같아야 하므로 버그로 보고합니다.

### jqlang__jq-2658
--jsonargs에 잘못된 JSON을 넘기고 $ARGS를 출력하면 assertion 실패
재현
[[CODE:1]]
잘못된 JSON이면 더 앞 단계에서 오류를 내는 것이 맞다고 생각합니다.

### jqlang__jq-2681
키워드 `label`을 바인딩 이름으로 쓸 수 없음
[[CODE:1]]
모든 키워드를 `$keyword` 형태의 바인딩 이름으로 쓸 수 있어야 합니다.

### jqlang__jq-2728
NO_COLOR 환경변수로 ANSI 색상 출력 끄기 지원
환경변수로 색상 출력을 제어할 수 있으면 좋겠습니다. wasm-terminal 안에서 jq를 돌리는데, jq 출력이 다른 프로그램으로 파이프될 때 색상을 끄고 싶습니다(브라우저에서는 WASI `isatty`가 지원되지 않음). `-M` 옵션으로 끌 수는 있지만 wasm-terminal에 예외 처리를 넣어야 합니다. 많은 CLI 프로그램이 지원하는 `NO_COLOR`를 지원해 주세요(no-color.org).

### jqlang__jq-2750
try/catch 두 개를 파이프로 연결하면 이상하게 동작함
try/catch를 파이프로 두 번 연결하면 첫 번째 try 식이 오류를 내지 않았는데도 첫 번째 catch가 실행되는 것 같습니다.
재현
[[CODE:1]]
기대 결과(gojq 동작)
[[CODE:2]]
#1859와 관련이 있을 수 있습니다.

### jqlang__jq-2839
decNumber 숫자 두 개에 jv_cmp()를 호출하면 여전히 세그폴트 발생 가능
OSS-fuzz 보고 건입니다. 재현 입력 `3E506760210+63E-6855002263`은 상수 폴딩이 숫자 덧셈에서 `jv_cmp()`를 더 이상 호출하지 않아 고쳐진 것처럼 보이지만 문제는 남아 있습니다. #2818 수정 이후에도 decNumber 숫자 두 개를 비교하면 크래시가 날 수 있습니다(정의되지 않은 동작 경고도 발생).
[[CODE:1]]
[[CODE:2]]

### jqlang__jq-2919
jq 프로그램 바로 앞에 `--`를 쓸 수 있게 해 주세요
jq는 옵션이 아닌 인자가 나온 뒤에도 옵션을 계속 인식합니다. 호환성 때문에 이 동작을 바꾸자는 것은 아니고, 적어도 `--`를 옵션 파싱 중단 표시로 인식하면 좋겠습니다. 명령행 도구에서 흔한 기능이고, 지금은 옵션 인식 위치에서 `--`를 넘기면 오류가 나므로 호환성 문제도 없습니다.
지금과 같아야 하는 동작
[[CODE:1]]
현재 `--` 동작
[[CODE:2]]
제안하는 `--` 동작
[[CODE:3]]
환경: jq 1.7

### preactjs__preact-2757
progress 요소의 value를 0으로 지정하면 속성이 제거됨
progress 요소에 value 0을 주면 Preact가 DOM에서 value 속성을 지웁니다. 스타일을 줄 때 Firefox는 `::-moz-progress-bar`를 100%로, WebKit은 `::-webkit-progress-value`를 0%로 보여 줘서 문제가 됩니다.
재현 (Preact 10.4.8)
- value가 0인 progress 요소 생성: `const Progress = () => <progress value={0} max="100" />;`
- 요소를 검사하면 value 속성이 없음
기대 결과: React와 같이 value 속성이 유지되어야 함
실제 결과: value를 0으로 지정하면 속성이 제거됨

### preactjs__preact-2896
compat memo를 쓰면 다시 렌더링할 때 자식 순서가 유지되지 않음
Preact 10.5.8
자식 컴포넌트를 preact/compat의 memo HOC로 감싸면 다시 렌더링할 때마다 순서가 바뀝니다. PR #2813 변경과 관련이 있어 보입니다.
재현
[[CODE:1]]
아무 li나 클릭하면 전체 순서가 뒤바뀝니다. Preact 개발자 도구에서 보이는 순서는 항상 맞습니다.
기대 결과: 10.5.7과 같은 동작. memo를 바꾸거나 빼면 정상적으로 렌더링됩니다.

### preactjs__preact-2927
`contentEditable=undefined`인 요소가 React에서는 되는데 Preact에서는 오류 발생
React에서는 동작합니다.
[[CODE:1]]
Preact에서는 오류가 납니다.
[[CODE:2]]

### preactjs__preact-3010
bigint 지원 추가
재현
[[CODE:1]]
기대 결과: `5n`을 `5` 또는 `5n`으로 렌더링(`5`가 더 좋음)
실제 결과
> TypeError
> can't assign to property "__" on 5n: not an object

### preactjs__preact-3062
"tabIndex" 속성이 제거되지 않고 "0"으로 설정됨
`tabIndex` 속성을 초기화(`undefined`로 설정)할 때 문제가 있습니다. `tabindex` 값으로 `undefined`를 주면 Preact가 속성을 제거하지 않고 값을 "0"으로 설정합니다.
재현
1. 예제에서 개발자 도구로 "Test button" 노드의 `tabindex` 속성 확인
2. "Switch tabindex" 버튼 클릭
3. "Test button" 노드의 `tabindex` 속성 다시 확인
기대 결과: DOM 노드에서 `tabindex` 속성이 제거되어야 합니다.
임시로 DOM 노드 ref를 잡아 훅에서 속성을 직접 지우고 있는데 바람직하지 않아 보입니다.

### preactjs__preact-3345
effect 정리(cleanup) 함수에서 예외가 나면 컴포넌트 언마운트가 실패함
컴포넌트의 effect 정리 함수에서 예외가 발생하면 컴포넌트가 제대로 언마운트되지 않고 DOM에 잔여 요소가 남으며 이후 정리 함수들도 호출되지 않습니다.
preact 10.5.15, preact-compat 3.19.0
재현
[[CODE:1]]
1초 뒤 `MainContent`의 첫 번째 effect 정리 함수가 예외를 던지면서 `MainContent` 언마운트가 중단됩니다. 두 번째 effect 정리 함수는 호출되지 않고 `<h1>Hello world</h1>`가 DOM에 남습니다. 그 뒤 `ErrorBoundary`가 내용을 렌더링해서 `<h1>Hello world</h1>`와 `<h2>Error! ...</h2>`가 동시에 DOM에 있는 상황이 됩니다.
콘솔 출력
[[CODE:2]]
기대 결과: React에서는 예외 후에도 두 번째 effect 정리 함수가 호출되고 `MainContent` 내용이 DOM에서 제거됩니다.
[[CODE:3]]

### preactjs__preact-3454
xlink:href 속성이 hhref로 잘못 변환됨
10.6.5에서도 재현됩니다. 다른 문제를 디버깅하다가 속성 처리 코드(props)에서 의심스러운 정규식을 발견했습니다.
[[CODE:1]]
`xlinkHref`와 `xlink:href`를 모두 `href`로 바꾸려는 의도로 보이는데 실제로는 `xlink:href`가 `hhref`가 됩니다.
재현: JSX 변환 없이 createElement를 직접 쓰는 경우에만 발생합니다(JSX는 속성 이름에 `:`를 허용하지 않음).
[[CODE:2]]
기대 결과: `<svg>` 안의 `<use>` 요소에 `href="#foo"` 속성이 설정되어야 함
실제 결과: `<use>`에 `hhref="#foo"`가 설정됨
정규식의 `[H:h]`를 `[H:h]+` 또는 `(H|:h)`로 바꿔야 할 것 같습니다.

### preactjs__preact-3562
v10.5.0부터 onInput과 onChange를 같이 쓰면 동작하지 않음
10.5.0부터 `onInput`과 `onChange`를 함께 정의하면 한쪽 콜백만 호출됩니다. 입력할 때 `onInput`만 호출됩니다.
확인한 내용
- `preact/compat`을 쓸 때만 발생
- input, textarea 요소에서 `onchange`를 `oninput`으로 바꾸는 변경(PR #2752)과 관련이 있어 보임
- 나중에 정의한 콜백이 앞의 콜백을 덮어씀
이렇게 하면 `onChange`만 호출되고
[[CODE:1]]
이렇게 하면 `onInput`만 호출됩니다.
[[CODE:2]]
재현: input 요소에 입력한 뒤 포커스를 밖으로 이동
기대 결과: 10.4.8은 입력 중에는 `onInput`, 포커스를 잃을 때 `onChange`를 호출했습니다. `preact/compat` 관련 로직이므로 React와 같아야 하는데, React는 키 입력마다 두 콜백을 모두 실행합니다.

### preactjs__preact-3567
새 상태 반영 로직 때문에 훅과 정리 함수가 예상치 않게 실행됨
최신 버전(10.8.0)으로 올린 뒤 훅의 정리(cleanup) 함수가 예상치 않게 실행되는 버그가 생겼습니다. 특히 마운트/언마운트용으로 쓰는 `useEffect(() => { ... }, [])`가 컴포넌트가 마운트/언마운트되지 않는데도 실행됩니다.
재현 핵심 코드
[[CODE:1]]
1. 예제에서 "hi" 클릭
2. alert 창이 뜸
기대 결과: 의존성 배열이 빈 `useEffect`의 정리 함수는 언마운트될 때만 호출되어야 하므로 위 예제에서는 alert가 뜨면 안 됩니다. 10.7.3까지는 정상이고 10.8.0부터 발생합니다.

### preactjs__preact-3689
useErrorBoundary에서 errorInfo 지원
`component.componentDidCatch`는 두 번째 인자로 `errorInfo`를 받는데 `useErrorBoundary`는 받지 못합니다. 여기에도 넘겨 주세요.

### preactjs__preact-3739
같은 틱에서 상태를 바꿨다가 되돌리면, 같은 틱의 props 변경에 따른 업데이트도 버려짐
온라인 REPL에서는 재현되지 않고 일반 Preact 환경에서만 발생해서 HTML 파일로 최소 재현 예제를 만들었습니다.
자식 컴포넌트가 상태 값을 바꿨다가 같은 틱 안에서 틱 시작 시점 값으로 다시 되돌리면, 같은 틱에 부모에게서 받은 props가 바뀌어도 자식이 다시 렌더링되지 않습니다. 상태 업데이트가 아무 변화가 없다고 판단하고 props가 바뀐 것은 고려하지 않은 채 일찍 멈추는 것 같습니다.
- 상태를 되돌리고 부모 업데이트가 한 틱 뒤에 일어나면 정상
- 상태를 되돌리지 않고 새 값으로 바꾸면 정상
- 상태를 되돌리면서 다른 상태를 새 값으로 바꾸면 정상
- 한 상태가 원래 값으로 되돌아가고, 같은 틱에 props가 새 값으로 바뀌는 경우에만 자식이 새 props로 갱신되지 않음

### preactjs__preact-3763
BehaviorSubject/Observable 구독 안에서 호출한 setState 콜백이 실행되지 않음
재현
[[CODE:1]]
구독(subscription) 안이나 구독 이후에 호출한 setState의 콜백이 실행되지 않습니다. 구독 전에는 정상이고 상태 값 자체는 항상 제대로 설정됩니다. 10.5.14에서는 정상입니다.
기대 결과: 구독 안이나 이후에도 setState 콜백이 실행되어야 함

### preactjs__preact-4152
<div>{ new String('hi') }</div>가 빈 화면으로 렌더링됨
[[CODE:1]]
문자열이 렌더링되지 않습니다. React에서는 됩니다.
보통은 기본 문자열을 렌더링하지만, 렌더링할 문자열 중 일부에 앱에서 쓰는 메타데이터를 붙여야 합니다.
[[CODE:2]]
는 허용되지 않고
[[CODE:3]]
는 됩니다. 그래서 Preact가 문자열처럼 취급하면서 메타데이터도 붙일 수 있는 객체가 필요합니다.

### preactjs__preact-4182
useErrorBoundary 때문에 목록 항목이 두 번 렌더링됨
목록 항목이 예외를 던지고 그 항목 안의 에러 바운더리가 잡으면, 항목이 오류 상태와 정상 상태로 두 번 렌더링되는 경우가 있습니다. todo 예제를 고쳐서 재현했습니다.
[[CODE:1]]
재현: "Buy new groceries"를 체크하면 두 번 렌더링됨
기대 결과: "Write my first post" 항목과 같은 방식으로 렌더링되어야 함

### preactjs__preact-4245
`@preact/compat`의 `render`를 여러 번 호출하면 `useId`가 중복 식별자를 생성함
재현 (Chrome 119)
[[CODE:1]]
Preact 렌더링 결과
[[CODE:2]]
`render(e(App, { secondId: false }), document.body);` 줄을 빼면 식별자가 고유합니다.
[[CODE:3]]
기대 결과: 반환값을 HTML `id`로 쓰면 중복 식별자가 문제가 됩니다. React는 제대로 처리합니다.
[[CODE:4]]
`render`를 여러 번 호출하는 것이 의도된 사용법인지는 모르겠지만 `@preact/compat`은 React 동작을 따라야 할 것 같습니다.

### preactjs__preact-4316
onFocusIn, onFocusOut 이벤트가 잘못 설정됨
10.19.7에 포함된 PR #4307에서 `onfocusin`, `onfocusout` 속성 이름을 `onFocusIn`, `onFocusOut`으로 바꾸면서 이 이벤트 리스너들이 동작하지 않습니다.
재현
1. 예제에서 위쪽 입력 필드를 클릭한 뒤 다음 입력 필드 클릭
2. 최상위 컴포넌트가 "No focus"에서 "Has focus"로 바뀌지 않음. `focusin` 이벤트 리스너가 호출되지 않음
개발자 도구로 보면 `onFocusIn` 속성이 `focusin`이 아니라 비표준 `FocusIn` 이벤트 리스너를 등록합니다.
기대 결과: `onFocusIn`이 예전 `onfocusin`처럼 `focusin` 이벤트 리스너를 등록해야 함(타입 선언 파일에서 `onfocusin`이 제거되었기 때문)

### preactjs__preact-4436
ref 정리(cleanup) 함수 지원
React 19 새 기능처럼 콜백 ref에서 정리 함수를 반환할 수 있으면 좋겠습니다.
[[CODE:1]]
MutationObserver 같은 DOM API를 Preact 컴포넌트에 연결하기 쉬워집니다. 지금은 훅/effect가 필요하고, 객체 ref와 effect를 쓰면 조건부 렌더링 로직을 반환 요소와 effect 사이에서 맞춰야 해서 실수하기 쉽습니다.

### sharkdp__bat-1892
파일 이름 접미사를 무시하는 `--ignored-suffix` 옵션 지원
PR #1687에서 알려진 백업/템플릿 파일 접미사를 무시하도록 지원했습니다. 무시할 접미사를 `~/.config/bat/config`에서 직접 지정할 수 있으면 좋겠습니다.
예
- .env.example
- .env.production
- config.json.production
설정 예
[[CODE:1]]

### sharkdp__bat-2201
짧은 옵션 `-P`, `-pp`가 설정 파일의 `--paging=always`보다 우선 적용되지 않음
`~/.config/bat/config`에 `--paging=always`를 설정했습니다. 긴 옵션 `bat --paging=never`로는 페이징을 끌 수 있는데 `bat -P`나 `bat -pp`는 동작하지 않습니다. 다른 짧은 옵션도 같은 문제가 있을 수 있습니다.
기대 결과: `bat -P`와 `bat -pp` 모두 페이징을 꺼야 함
환경: bat 0.20.0, Linux 5.16.15-arch1-1 (pacman 설치)
[[CODE:1]]
[[CODE:2]]
설정 파일
[[CODE:3]]
[[CODE:4]]

### sharkdp__bat-2260
--map-syntax와 --ignored-suffix 옵션을 같이 쓸 수 없음
재현
1. YAML 문법의 `foo.demo` 파일 준비
[[CODE:1]]
2. `bat --map-syntax "*.demo:YAML" foo.demo`로 출력하면 YAML 구문 강조가 됨
[[CODE:2]]
3. `foo.demo`를 `foo.demo.example`로 복사한 뒤 `bat --map-syntax "*.demo:YAML" --ignored-suffix ".example" foo.demo.example`로 출력하면 YAML 구문 강조가 안 됨
[[CODE:3]]
4. 내장 문법 매핑에 `--ignored-suffix ".example"`만 쓰면 정상
[[CODE:4]]
기대 결과: `--map-syntax`와 `--ignored-suffix`를 함께 쓸 수 있어야 함
[[CODE:5]]
환경: bat 0.20.0, macOS 12.2, Homebrew 설치
[[CODE:6]]
[[CODE:7]]
[[CODE:8]]
설정 파일 없음
[[CODE:9]]

### sharkdp__bat-2393
`bat cache --clear`에 `--target`을 지정하면 그 디렉터리를 비워야 함
`bat cache --clear`는 `--target` 디렉터리 인자를 받지만 항상 기본 캐시 디렉터리를 비웁니다. `--target`이 주어지면 그 디렉터리를 비워야 합니다. 그러면 임시 디렉터리에서 `bat cache --clear`를 테스트할 수 있습니다. 관련 통합 테스트는 이미 작성되어 있고 `cache_clear` 함수의 `ignore` 표시만 지우면 됩니다.

### sharkdp__bat-2650
Windows에서 bat의 언어 색상 감지가 대소문자를 구분하는 것 같음
NuGet.Config라는 nuget 설정 파일이 있습니다.
[[CODE:1]]
bat 설정 파일에서 `.config` 확장자를 XML로 매핑해 두었습니다: `--map-syntax='*.config:XML'`
`bat NuGet.Config`로 실행하면 색상이 안 나오고 `bat NuGet.config`로 실행하면 색상이 나옵니다. 파일 이름의 확장자를 소문자(`NuGet.config`)로 바꿔도 결과가 같습니다.
재현: 확장자가 전부 소문자가 아니거나, 명령행에 전부 소문자로 입력하지 않은 파일을 bat로 출력
현재: 구문 강조 색상 없이 출력
기대 결과: 구문 강조 색상으로 출력
환경: bat 0.22.1, Windows (chocolatey 설치)
[[CODE:2]]
[[CODE:3]]
[[CODE:4]]

### sharkdp__bat-2835
파일 경로가 길면 헤더가 깨짐
재현: 아주 긴 파일 경로로 bat 실행
현재
[[CODE:1]]
기대 결과
[[CODE:2]]
환경: bat 0.24.0, Linux 5.15.0
[[CODE:3]]
[[CODE:4]]
[[CODE:5]]
[[CODE:6]]

### sharkdp__bat-3108
0.24.0부터 [bat --paging=never --plain]인데도 페이징됨
MinGW-x64 환경입니다.
1. bat `0.23.0-3`에서 `bat --paging=never --plain myfile.txt` 실행 → 기대대로 페이징 안 됨
2. bat `0.24.0-2`에서 같은 명령 실행 → 여전히 페이징됨
`--paging=never`와 `--plain`을 같이 쓸 때만 발생합니다. 임시 방법: `--paging=never --plain` 대신 `-pp` 사용
설치: msys2 mingw64 저장소 패키지
[[CODE:1]]

### sharkdp__bat-562
파일 이름이 "cache"의 앞부분과 같으면 bat이 오동작함
"cache"라는 파일 문제는 #245에서 발견되어 #275에서 고쳐졌습니다. 그런데 `clap` 파서가 하위 명령 이름을 정확히 일치시키지 않고 "cache"의 앞부분만 맞아도 인식합니다. 그래서 `bat c`(또는 "ca", "cac", "cach")를 실행하면
1. "cache"라는 파일이 있으면 그 파일을 대신 출력하고(엉뚱한 파일!)
2. 없으면 `--build`/`--clear`가 필요하다는 오류 메시지를 출력합니다.
하위 명령을 쓰지 말고 `--cache` 같은 옵션으로 바꾸는 게 좋겠습니다.
