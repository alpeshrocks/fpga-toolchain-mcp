module select_add (
    input  wire        sel,
    input  wire [15:0] a,
    input  wire [15:0] b,
    input  wire [15:0] c,
    output wire [15:0] y
);
    wire [15:0] with_b = a + b;
    wire [15:0] with_c = a + c;

    assign y = sel ? with_b : with_c;
endmodule
