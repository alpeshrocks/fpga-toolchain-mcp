module saturating_add (
    input  wire [7:0] a,
    input  wire [7:0] b,
    output wire [7:0] sum,
    output wire       saturated
);
    wire [7:0] wide = a + b;

    assign saturated = (wide > 8'hFF);
    assign sum       = saturated ? 8'hFF : wide;
endmodule
